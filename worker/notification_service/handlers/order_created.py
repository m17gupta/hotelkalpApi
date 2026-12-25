import logging
from ..common.events import BaseEvent
from ..common.router import router
from ..common.db import db_session_context, get_tenant_motor_db
from ..providers.smtp import SMTPProvider
from ..notifications.models import EmailPayload
from ..common.template_utils import build_rendered_notification_html
from ..common.connection_resolver import (
    extract_tenant_smtp_and_name_async,
    resolve_email_connection,
)
from ..common.fixed_templates import render_fixed_template
from app.core.config import get_settings
from app.services.email_connections import active_smtp_configuration
from ..common.governed_staging import stage_fixed_canary

logger = logging.getLogger(__name__)


async def handle_order_created(event: BaseEvent) -> None:
    """
    Handles 'order_created' event to send order confirmation notifications.
    """
    payload = event.payload
    event_type = event.event_type
    tenant_id = event.tenant_id
    orderNumber = payload.get("orderNumber")
    userEmail = payload.get("userEmail")
    
    logger.info("Handling order notification tenant=%s event=%s", tenant_id, event.event_id)

    if not userEmail:
        logger.error("Order notification blocked code=recipient_missing event=%s", event.event_id)
        return

    # 1. Get MongoDB database via motor for multitenant SMTP/notification settings
    motor_db = await get_tenant_motor_db(tenant_id)
    if motor_db is None:
        logger.error("Order notification blocked code=tenant_storage_unavailable event=%s", event.event_id)
        return

    tenant_smtp, business_name = await extract_tenant_smtp_and_name_async(motor_db)

    if stage_fixed_canary(
        event, template_key="commerce.order.confirmed", audience_kind="customer",
        recipients=[str(userEmail)], context={"orderNumber": str(orderNumber or "")[:120]},
        work_key="order",
    ):
        logger.info("Order notification staged through governed delivery event=%s", event.event_id)
        return

    with db_session_context() as db:
        governed_smtp = active_smtp_configuration(db, get_settings(), tenant_id)

    connection = resolve_email_connection(
        governed_smtp or tenant_smtp,
        "commerce.order.confirmed",
        business_name=business_name,
    )
    if connection is None:
        logger.error("Order notification blocked code=connection_unavailable event=%s", event.event_id)
        return
    smtpDetails = connection.smtp

    # Try multiple eventType values to find the matching email template.
    # The canonical event is "commerce.order.created", but tenants may have
    # templates stored under legacy names like "order-confirmation" or "order.created".
    email_template = await motor_db["cms_proposal"].find_one(
        {
            "eventType": {"$in": [
                event_type,          # "commerce.order.created" (canonical outbox event)
                "order-confirmation", # Legacy / UI-stored event type
                "order.created",      # Older fallback
            ]},
            "type": "notification",
            "isActive": True,
        }
    )

    try:
        if connection.template_mode == "fixed_default" or not email_template:
            subject, email_html, text_content = render_fixed_template(
                "commerce.order.confirmed",
                {"order_number": orderNumber or ""},
                business_name=business_name,
            )
        else:
            subject = f"Order Confirmed - {orderNumber}"
            text_content = ""
            titleTemplate = {
                "title": f"Order Confirmed - {orderNumber}",
                "subheading": "Your order has been placed successfully!",
                "store": {
                    "name": smtpDetails.get("fromName") or business_name,
                    "logo": "https://www.nestcraftliving.com/assets/Image/nestcraft-logo.svg" if "nestcraft" in business_name.lower() else "",
                },
                "theme": {
                    "header": {
                        "logo": {
                            "bgColor": "#ffffff",
                            "align": "center",
                            "paddingY": "20px",
                            "borderColor": "#eef0f4",
                            "height": "36px",
                        },
                        "bgColor": "#2563eb",
                        "fontColor": "#ffffff",
                        "iconBg": "rgba(255,255,255,0.2)",
                        "titleFontSize": "26px",
                        "titleFontWeight": "700",
                        "subFontColor": "rgba(255,255,255,0.85)",
                        "subFontSize": "15px",
                        "subFontWeight": "400",
                    },
                },
            }
            email_html = await build_rendered_notification_html(motor_db, email_template["html"], payload, titleTemplate)
    except Exception as exc:
        logger.error("Order notification render failed code=template_render_failed exc=%s event=%s", exc, event.event_id)
        return

    template_meta = (email_template or {}).get("meta", {})
    sender_email = smtpDetails.get("fromEmail") or smtpDetails.get("from_email") or template_meta.get("fromEmail")
    sender_name = smtpDetails.get("fromName") or smtpDetails.get("from_name") or template_meta.get("fromName") or business_name

    provider = SMTPProvider()

    try:
        accepted = provider.send(
            EmailPayload(
                to_emails=[userEmail],
                subject=subject,
                html_content=email_html,
                text_content=text_content,
                sender_email=sender_email,
                sender_name=sender_name,
            ),
            smtpDetails,
        )
        if not accepted:
            raise RuntimeError("SMTP provider rejected the order confirmation")
        logger.info("Order confirmation accepted for order=%s connection=%s", orderNumber, connection.source)
    except Exception:
        logger.error("Order notification delivery failed code=legacy_delivery_failed event=%s", event.event_id)

# Register the handler
router.register("commerce.order.created", handle_order_created)
