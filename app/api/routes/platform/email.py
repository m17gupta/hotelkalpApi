from __future__ import annotations

import html
import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import SessionContext, get_current_session
from app.db.models import TenantModel
from app.db.session import get_db_session
from app.services.email_connections import (
    active_smtp_configuration,
    platform_default_smtp_configuration,
)
from app.services.email_smtp_transport import handoff_direct_message

logger = logging.getLogger(__name__)

router = APIRouter(tags=["platform-email"])


class SmtpConfigInput(BaseModel):
    host: str | None = None
    port: int | None = None
    user: str | None = None
    pass_: str | None = Field(default=None, alias="pass")
    from_: str | None = Field(default=None, alias="from")

    model_config = {"populate_by_name": True}


class SendEmailPayload(BaseModel):
    to: str = Field(..., description="Recipient email (single or comma-separated)")
    subject: str = Field(..., description="Email subject")
    text: str | None = None
    html: str | None = None
    tenantSlug: str | None = None
    type: str | None = None
    smtpConfig: SmtpConfigInput | None = None


@router.post("/send-email")
def send_email(
    payload: SendEmailPayload,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    session: SessionContext = Depends(get_current_session),
):
    raw_recipients = [r.strip() for r in payload.to.split(",") if r.strip()]
    if not raw_recipients:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": "Recipient email ('to') is required."},
        )

    email_pattern = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    valid_recipients: list[str] = []
    for r in raw_recipients:
        if not email_pattern.match(r):
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"success": False, "error": f"Invalid recipient email address: '{r}'"},
            )
        valid_recipients.append(r.lower())

    if not payload.subject or not payload.subject.strip():
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": "Email subject is required."},
        )

    smtp: dict[str, Any] | None = None

    # 1. Custom SMTP if explicitly provided in request body
    if (
        payload.smtpConfig
        and payload.smtpConfig.host
        and payload.smtpConfig.user
        and payload.smtpConfig.pass_
    ):
        port = payload.smtpConfig.port or 465
        smtp = {
            "host": payload.smtpConfig.host.strip(),
            "port": port,
            "username": payload.smtpConfig.user.strip(),
            "password": payload.smtpConfig.pass_.strip(),
            "fromEmail": (payload.smtpConfig.from_ or payload.smtpConfig.user).strip().lower(),
            "fromName": "Kalp Platform",
            "encryption": "SSL" if port == 465 else "STARTTLS",
            "connectionId": None,
            "credentialRef": None,
        }

    # 2. Check tenant-specific verified active SMTP connection
    tenant_identifier = payload.tenantSlug or session.tenant_slug or session.tenant_id
    if smtp is None and tenant_identifier:
        try:
            tenant = db.scalar(
                select(TenantModel).where(
                    (TenantModel.slug == str(tenant_identifier))
                    | (TenantModel.id == str(tenant_identifier))
                )
            )
            if tenant:
                smtp = active_smtp_configuration(db, settings, tenant.id)
        except Exception as err:
            logger.warning("Failed to lookup tenant SMTP config for %s: %s", tenant_identifier, err)

    # 3. Fallback to platform default SMTP configuration
    if smtp is None:
        smtp = platform_default_smtp_configuration(settings)

    # 4. Fallback to settings / env SMTP values directly
    if smtp is None and settings.smtp_host and settings.smtp_username and settings.smtp_password:
        port = settings.smtp_port or 465
        encryption = (settings.smtp_encryption or ("SSL" if port == 465 else "STARTTLS")).upper()
        smtp = {
            "host": settings.smtp_host,
            "port": port,
            "username": settings.smtp_username,
            "password": settings.smtp_password,
            "fromEmail": settings.smtp_from_email or settings.smtp_username,
            "fromName": settings.smtp_from_name or "Kalp Platform",
            "encryption": encryption,
            "connectionId": None,
            "credentialRef": None,
        }

    if smtp is None:
        logger.error("No SMTP configuration available to send email.")
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "success": False,
                "error": "Email dispatch service is not configured on the platform.",
            },
        )

    # Prepare HTML content
    if payload.html:
        formatted_html = payload.html
    else:
        escaped_text = html.escape(payload.text or "").replace("\n", "<br/>")
        formatted_html = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; line-height: 1.6; color: #1e293b; margin: 0; padding: 24px; background: #f8fafc; }}
    .card {{ background: #ffffff; border-radius: 12px; padding: 28px; border: 1px solid #e2e8f0; max-width: 600px; margin: 0 auto; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05); }}
    .header {{ font-size: 18px; font-weight: 700; color: #0f172a; margin-bottom: 16px; border-bottom: 2px solid #e2e8f0; padding-bottom: 12px; }}
    .content {{ font-size: 14px; color: #334155; line-height: 1.6; }}
    .footer {{ margin-top: 24px; padding-top: 14px; border-top: 1px solid #f1f5f9; font-size: 12px; color: #94a3b8; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="header">{html.escape(payload.subject)}</div>
    <div class="content">{escaped_text}</div>
    <div class="footer">Sent securely via Kalp Platform</div>
  </div>
</body>
</html>"""

    try:
        result = handoff_direct_message(
            smtp,
            recipients=valid_recipients,
            subject=payload.subject.strip(),
            text=payload.text or "",
            html=formatted_html,
        )
        if result.outcome == "accepted":
            logger.info("Email delivered successfully to %s", valid_recipients)
            return {
                "success": True,
                "provider": "smtp",
                "id": result.provider_message_id or "smtp-direct",
                "message": f"Email successfully sent to {', '.join(valid_recipients)}",
            }
        else:
            logger.error("Email delivery rejected outcome=%s code=%s", result.outcome, result.error_code)
            return JSONResponse(
                status_code=status.HTTP_502_BAD_GATEWAY,
                content={
                    "success": False,
                    "error": f"Email delivery failed: {result.error_code or result.outcome}",
                },
            )
    except Exception as exc:
        logger.exception("Failed to dispatch email to %s: %s", valid_recipients, exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"success": False, "error": str(exc)},
        )
