from __future__ import annotations

import html as html_lib
import logging
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.services.email_connections import active_smtp_configuration, platform_default_smtp_configuration
from app.services.email_smtp_transport import handoff_direct_message

logger = logging.getLogger(__name__)


def send_user_invitation_email(
    db: Session,
    settings: Settings,
    *,
    recipient_email: str,
    inviter_name: str,
    business_names: list[str],
    token: str,
    tenant_id: str | None = None,
    base_url: str | None = None,
) -> bool:
    """Send an invitation email to a new user with a link to accept and set password."""
    smtp = (
        (active_smtp_configuration(db, settings, tenant_id) if tenant_id else None)
        or platform_default_smtp_configuration(settings)
    )
    if smtp is None:
        logger.warning("SMTP configuration not available for invitation to %s", recipient_email)
        return False

    resolved_base_url = (base_url or settings.public_web_url or "http://localhost:3000").rstrip("/")
    accept_url = f"{resolved_base_url}/accept-invitation?token={token}"
    businesses_str = ", ".join(business_names) if business_names else "Kalp Workspace"
    safe_inviter = html_lib.escape(inviter_name or "A team administrator")
    safe_businesses = html_lib.escape(businesses_str)
    safe_accept_url = html_lib.escape(accept_url, quote=True)

    subject = f"Invitation to join {businesses_str} on Kalp"

    text = (
        f"Hi there,\n\n"
        f"{inviter_name or 'A team administrator'} has invited you to join {businesses_str} on Kalp.\n\n"
        f"To accept your invitation and set up your password, open the link below:\n"
        f"{accept_url}\n\n"
        f"Note: This invitation link is valid for 7 days.\n\n"
        f"If you weren't expecting this invitation, you can safely ignore this email.\n\n"
        f"Best regards,\n"
        f"The Kalp Team"
    )

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Workspace Invitation</title>
</head>
<body style="margin:0;padding:32px 16px;background-color:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <div style="max-width:560px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e2e8f0;box-shadow:0 8px 24px rgba(15,23,42,0.06);">
    <div style="padding:24px 32px;background:linear-gradient(135deg,#0f172a 0%,#1e293b 100%);color:#ffffff;">
      <div style="font-size:18px;font-weight:700;letter-spacing:0.02em;">Kalp</div>
      <div style="font-size:13px;color:#cbd5e1;margin-top:4px;">Workspace Invitation</div>
    </div>
    <div style="padding:32px;">
      <h1 style="margin:0 0 12px;font-size:20px;font-weight:700;color:#0f172a;">You&rsquo;ve been invited to {safe_businesses}</h1>
      <p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:#475569;">
        <strong>{safe_inviter}</strong> has invited you to collaborate in <strong>{safe_businesses}</strong> on Kalp.
      </p>
      <p style="margin:0 0 24px;font-size:15px;line-height:1.6;color:#475569;">
        Click the button below to accept your invitation, set your password, and get started:
      </p>
      <div style="text-align:center;margin:28px 0;">
        <a href="{safe_accept_url}" target="_blank" style="display:inline-block;background-color:#16a34a;color:#ffffff;padding:13px 28px;border-radius:8px;text-decoration:none;font-weight:600;font-size:15px;">Accept Invitation &amp; Set Password</a>
      </div>
      <p style="margin:24px 0 0;font-size:12px;line-height:1.5;color:#64748b;word-break:break-all;">
        If the button doesn&rsquo;t work, copy and paste this link into your browser:<br>
        <a href="{safe_accept_url}" style="color:#16a34a;text-decoration:underline;">{safe_accept_url}</a>
      </p>
      <div style="margin-top:28px;padding-top:16px;border-top:1px solid #e2e8f0;font-size:12px;line-height:1.5;color:#94a3b8;">
        This invitation link expires in 7 days. If you didn&rsquo;t expect this email, you can safely ignore it.
      </div>
    </div>
  </div>
</body>
</html>"""

    result = handoff_direct_message(
        smtp,
        recipients=[recipient_email],
        subject=subject,
        text=text,
        html=html,
    )
    return result.outcome == "accepted"


def send_project_access_granted_email(
    db: Session,
    settings: Settings,
    *,
    recipient_email: str,
    granter_name: str,
    business_names: list[str],
    tenant_id: str | None = None,
    base_url: str | None = None,
) -> bool:
    """Send notification to an existing user that new project/business access has been granted."""
    smtp = (
        (active_smtp_configuration(db, settings, tenant_id) if tenant_id else None)
        or platform_default_smtp_configuration(settings)
    )
    if smtp is None:
        logger.warning("SMTP configuration not available for project access notice to %s", recipient_email)
        return False

    resolved_base_url = (base_url or settings.public_web_url or "http://localhost:3000").rstrip("/")
    login_url = f"{resolved_base_url}/business-login"
    businesses_str = ", ".join(business_names) if business_names else "Kalp Workspace"
    safe_granter = html_lib.escape(granter_name or "A team administrator")
    safe_businesses = html_lib.escape(businesses_str)
    safe_login_url = html_lib.escape(login_url, quote=True)

    subject = f"Access granted to {businesses_str} on Kalp"

    text = (
        f"Hi there,\n\n"
        f"{granter_name or 'A team administrator'} has granted you access to {businesses_str} on Kalp.\n\n"
        f"You can sign in with your existing account credentials here:\n"
        f"{login_url}\n\n"
        f"Best regards,\n"
        f"The Kalp Team"
    )

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Workspace Access Granted</title>
</head>
<body style="margin:0;padding:32px 16px;background-color:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <div style="max-width:560px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e2e8f0;box-shadow:0 8px 24px rgba(15,23,42,0.06);">
    <div style="padding:24px 32px;background:linear-gradient(135deg,#0f172a 0%,#1e293b 100%);color:#ffffff;">
      <div style="font-size:18px;font-weight:700;letter-spacing:0.02em;">Kalp</div>
      <div style="font-size:13px;color:#cbd5e1;margin-top:4px;">Workspace Access Granted</div>
    </div>
    <div style="padding:32px;">
      <h1 style="margin:0 0 12px;font-size:20px;font-weight:700;color:#0f172a;">You now have access to {safe_businesses}</h1>
      <p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:#475569;">
        <strong>{safe_granter}</strong> has granted your account access to <strong>{safe_businesses}</strong> on Kalp.
      </p>
      <p style="margin:0 0 24px;font-size:15px;line-height:1.6;color:#475569;">
        You can sign in using your existing password to open the workspace right away:
      </p>
      <div style="text-align:center;margin:28px 0;">
        <a href="{safe_login_url}" target="_blank" style="display:inline-block;background-color:#16a34a;color:#ffffff;padding:13px 28px;border-radius:8px;text-decoration:none;font-weight:600;font-size:15px;">Sign In to Kalp</a>
      </div>
      <div style="margin-top:28px;padding-top:16px;border-top:1px solid #e2e8f0;font-size:12px;line-height:1.5;color:#94a3b8;">
        If you did not expect access to this workspace, please contact your administrator.
      </div>
    </div>
  </div>
</body>
</html>"""

    result = handoff_direct_message(
        smtp,
        recipients=[recipient_email],
        subject=subject,
        text=text,
        html=html,
    )
    return result.outcome == "accepted"
