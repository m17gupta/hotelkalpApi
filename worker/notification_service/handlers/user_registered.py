

import logging
from datetime import datetime, timezone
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


async def handle_user_registered(event: BaseEvent) -> None:
    """
    Handles 'user.created' event to send welcome emails.
    """
    payload = event.payload
    user_id = payload.get("user_id")
    email = payload.get("email")
    username = payload.get("username")
    tenant_id = event.tenant_id or payload.get("tenant_id")
    event_type = payload.get("event_type")

    logger.info("Handling welcome notification tenant=%s event=%s", tenant_id, event.event_id)

    # 1. Get PostgreSQL session
    with db_session_context() as db:
        governed_smtp = active_smtp_configuration(db, get_settings(), tenant_id)

    # 2. Get MongoDB database via motor for multitenant SMTP/notification settings
    motor_db = await get_tenant_motor_db(tenant_id)

    if motor_db is None or not email:
        raise ValueError("User welcome email is missing tenant storage or recipient")

    tenant_smtp, business_name = await extract_tenant_smtp_and_name_async(motor_db)

    if stage_fixed_canary(
        event, template_key="security.user.welcome", audience_kind="event_actor",
        recipients=[str(email)],
        context={"businessName": business_name[:160]},
        work_key="welcome",
    ):
        logger.info("Welcome notification staged through governed delivery event=%s", event.event_id)
        return

    connection = resolve_email_connection(
        governed_smtp or tenant_smtp,
        "security.user.welcome",
        business_name=business_name,
    )
    if connection is None:
        raise ValueError("No governed email connection is available")
    smtpDetails = connection.smtp

    email_template = await motor_db["cms_proposal"].find_one(
        {"eventType": event_type if event_type else "user.created", "type": "email_template", "isActive": True}
    )

    # 3. Build dynamic values for the template placeholders
    login_time = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    display_name = username or email  # fall back to email if no username

    context = {
        "name": display_name,
        "email": email,
        "login_time": login_time,
    }

    if connection.template_mode == "fixed_default" or not email_template:
        subject, rendered_html, text_content = render_fixed_template(
            "security.user.welcome",
            {"business_name": business_name},
            business_name=business_name,
        )
    else:
        subject = f"Welcome to {business_name}"
        rendered_html = await build_rendered_notification_html(motor_db, email_template["html"], context)
        text_content = (
            f"Hi {display_name},\n\n"
            f"Your account ({email}) was signed in at {login_time}.\n\n"
            "If this wasn't you, please reset your password and contact support.\n\n"
            f"Best regards,\nThe {business_name} Team"
        )

    provider = SMTPProvider()

    provider.send(
        EmailPayload(
            to_emails=[email],
            subject=subject,
            html_content=rendered_html,
            text_content=text_content,
            sender_email=smtpDetails.get("fromEmail") or smtpDetails.get("from_email"),
            sender_name=smtpDetails.get("fromName") or smtpDetails.get("from_name") or business_name,
        ),
        smtpDetails,
    )


# Register the handler
router.register("user.created", handle_user_registered)
