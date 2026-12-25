import html
import logging
import re
from datetime import UTC, datetime
from email.utils import parseaddr
from typing import Any

from bson import ObjectId

from ..common.db import get_tenant_motor_db
from ..common.events import BaseEvent
from ..common.connection_resolver import (
    ResolvedEmailConnection,
    extract_tenant_smtp_and_name_async,
    resolve_email_connection,
)
from ..common.fixed_templates import render_fixed_template
from ..common.router import router
from ..notifications.models import EmailPayload
from ..providers.smtp import SMTPProvider
from ..common.db import db_session_context
from app.core.config import get_settings
from app.services.email_connections import active_smtp_configuration
from app.services.email_delivery import queue_dispatch
from app.services.email_dispatches import recipient_hash, stage_event_dispatch

logger = logging.getLogger(__name__)

_MAIL_TAG = re.compile(r"\[([A-Za-z0-9_-]+|all_fields)\]")


def _reference_query(value: str) -> dict[str, Any]:
    candidates: list[Any] = [value]
    try:
        candidates.append(ObjectId(value))
    except Exception:
        pass
    return {"$in": candidates}


def _render_mail_tags(template: str, values: dict[str, Any], *, html_output: bool) -> str:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key == "all_fields":
            rows = [f"{field}: {value}" for field, value in sorted(values.items())]
            rendered = "\n".join(rows)
        else:
            rendered = str(values.get(key, ""))
        return html.escape(rendered).replace("\n", "<br>") if html_output else rendered

    return _MAIL_TAG.sub(replace, template)


def _recipients(value: object) -> list[str]:
    return [address.strip() for address in str(value or "").split(",") if address.strip()]


async def _set_workflow_status(database, submission_id: str, status: str, detail: str | None = None) -> None:
    workflow: dict[str, Any] = {
        "workflow.status": status,
        "workflow.updatedAt": datetime.now(UTC),
    }
    if detail:
        workflow["workflow.detail"] = detail[:200]
    await database["form_data"].update_one(
        {"_id": _reference_query(submission_id)}, {"$set": workflow}
    )


async def handle_form_submitted(event: BaseEvent) -> None:
    """Resolve a reference-only form event and attempt its stored email workflow."""
    submission_id = str(event.payload.get("submissionId") or "")
    form_id = str(event.payload.get("formId") or "")
    if not submission_id or not form_id:
        raise ValueError("Form event is missing submissionId or formId")

    database = await get_tenant_motor_db(event.tenant_id)
    if database is None:
        raise ValueError("Tenant notification database is unavailable")

    submission = await database["form_data"].find_one(
        {"_id": _reference_query(submission_id)}
    )
    form = await database["forms"].find_one({"_id": _reference_query(form_id)})
    if submission is None or form is None:
        raise ValueError("Referenced form or submission was not found")

    settings = form.get("settings") or {}
    if not settings.get("sendEmail"):
        await _set_workflow_status(database, submission_id, "disabled")
        return

    email_settings = settings.get("email") or {}
    recipients = _recipients(email_settings.get("to"))
    if not recipients:
        await _set_workflow_status(database, submission_id, "failed", "Recipient is not configured")
        raise ValueError("Form email recipient is not configured")

    platform_settings = get_settings()
    governed_canary = (
        platform_settings.email_dispatch_queue_enabled
        and platform_settings.email_delivery_worker_enabled
        and event.tenant_id in platform_settings.email_delivery_tenants
    )
    if governed_canary:
        form_name = str(form.get("name") or form.get("title") or "Form")[:160]
        with db_session_context() as control_db:
            for recipient in sorted(set(recipients)):
                recipient_key = recipient_hash(platform_settings, event.tenant_id, recipient)[7:23]
                staged = stage_event_dispatch(
                    control_db, settings=platform_settings, template_database={},
                    tenant_id=event.tenant_id, source_event_id=event.event_id,
                    event_name="form.submitted",
                    idempotency_key=f"form:{event.event_id}:{recipient_key}",
                    template_id="fixed:business.form.submitted",
                    template_revision_id="fixed:business.form.submitted:v1",
                    connection_policy="business_then_fixed_default",
                    audience_policy={"kind": "explicit_internal", "source": "stored_form_configuration"},
                    recipients=[recipient], context={"formName": form_name},
                    actor_id="notification-router",
                )
                if staged.dispatch["status"] == "staged":
                    queue_dispatch(
                        control_db, settings=platform_settings, tenant_id=event.tenant_id,
                        dispatch_id=staged.dispatch["id"], actor_id="notification-router",
                        actor_email=None, reason="Allowlisted Forms migration canary.",
                    )
        await _set_workflow_status(database, submission_id, "queued")
        logger.info(
            "Form notification staged through governed delivery tenant=%s submission=%s count=%s",
            event.tenant_id, submission_id, len(set(recipients)),
        )
        return

    tenant_smtp, business_name = await extract_tenant_smtp_and_name_async(database)
    with db_session_context() as control_db:
        governed_smtp = active_smtp_configuration(control_db, get_settings(), event.tenant_id)
    resolved_tenant_smtp = governed_smtp or tenant_smtp or {}
    connection = resolve_email_connection(
        resolved_tenant_smtp,
        "business.form.submitted",
        business_name=business_name,
    )
    if connection is None:
        await _set_workflow_status(
            database,
            submission_id,
            "failed",
            "Business SMTP is unavailable and the platform fallback is not active",
        )
        raise ValueError("No governed email connection is available")
    smtp_details = connection.smtp

    values = submission.get("data") or {}
    if connection.template_mode == "fixed_default":
        subject, body, text_body = render_fixed_template(
            "business.form.submitted",
            {"form_name": form.get("name") or form.get("title") or "Form"},
            business_name=business_name,
        )
    else:
        subject = _render_mail_tags(str(email_settings.get("subject") or "New form submission"), values, html_output=False)
        body = _render_mail_tags(str(email_settings.get("body") or "[all_fields]"), values, html_output=True)
        text_body = _render_mail_tags(str(email_settings.get("body") or "[all_fields]"), values, html_output=False)
    rendered_from = _render_mail_tags(str(email_settings.get("from") or ""), values, html_output=False)
    sender_name, sender_email = parseaddr(rendered_from)
    sender_email = sender_email or smtp_details.get("fromEmail") or smtp_details.get("from_email")
    sender_name = sender_name or smtp_details.get("fromName") or smtp_details.get("from_name") or business_name
    reply_to = _render_mail_tags(str(email_settings.get("replyTo") or ""), values, html_output=False) or None

    accepted = SMTPProvider().send(
        EmailPayload(
            to_emails=recipients,
            subject=subject[:998],
            html_content=body,
            text_content=text_body,
            sender_email=sender_email,
            sender_name=sender_name,
            reply_to=reply_to,
        ),
        smtp_details,
    )
    if not accepted:
        await _set_workflow_status(database, submission_id, "failed", "SMTP provider rejected the delivery attempt")
        raise RuntimeError("SMTP provider rejected the form notification")

    await _set_workflow_status(database, submission_id, "accepted")
    logger.info(
        "Form notification accepted by SMTP for tenant=%s submission=%s connection=%s",
        event.tenant_id,
        submission_id,
        connection.source,
    )


router.register("form.submitted", handle_form_submitted)
