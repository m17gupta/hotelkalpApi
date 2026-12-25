from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Callable

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.services.email_delivery import complete_attempt
from app.services.email_delivery_preparation import PreparedEmailDelivery
from app.services.email_delivery_preparation import prepare_leased_delivery


@dataclass(frozen=True)
class SMTPHandoffResult:
    outcome: str
    provider_message_id: str | None
    error_code: str | None


def handoff_direct_message(
    smtp: dict, *, recipients: list[str], subject: str, text: str,
    html: str | None = None,
    timeout_seconds: float = 10.0, smtp_factory: Callable = smtplib.SMTP,
    smtp_ssl_factory: Callable = smtplib.SMTP_SSL,
) -> SMTPHandoffResult:
    """Send one security message through an already verified SMTP connection."""
    sender_email = str(smtp.get("fromEmail") or "").strip().lower()
    sender_name = str(smtp.get("fromName") or "").strip()
    if not sender_email or not recipients:
        return SMTPHandoffResult("terminal_failure", None, "configuration_missing")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((sender_name, sender_email)) if sender_name else sender_email
    message["To"] = ", ".join(recipients)
    message.set_content(text)
    if html:
        message.add_alternative(html, subtype="html")
    host, port = str(smtp.get("host") or ""), int(smtp.get("port") or 0)
    encryption = str(smtp.get("encryption") or "").upper()
    client = None
    try:
        context = ssl.create_default_context()
        if encryption == "SSL" or port == 465:
            client = smtp_ssl_factory(host, port, timeout=timeout_seconds, context=context)
        elif encryption in ("STARTTLS", "TLS"):
            client = smtp_factory(host, port, timeout=timeout_seconds)
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
        else:
            return SMTPHandoffResult("terminal_failure", None, "encryption_invalid")
        if smtp.get("username"):
            if not smtp.get("password"):
                return SMTPHandoffResult("terminal_failure", None, "credential_missing")
            client.login(smtp["username"], smtp["password"])
        refused = client.send_message(message)
        return SMTPHandoffResult("terminal_failure", None, "recipient_refused") if refused else SMTPHandoffResult("accepted", str(message.get("Message-ID") or "smtp"), None)
    except (ValueError, smtplib.SMTPAuthenticationError):
        return SMTPHandoffResult("terminal_failure", None, "authentication_failed")
    except (TimeoutError, ConnectionError, OSError, smtplib.SMTPException):
        return SMTPHandoffResult("retryable_failure", None, "smtp_delivery_failed")
    finally:
        if client is not None:
            try: client.quit()
            except (OSError, smtplib.SMTPException): pass


def _message(prepared: PreparedEmailDelivery) -> EmailMessage:
    if len(prepared.recipients) != 1:
        raise ValueError("Governed SMTP handoff requires exactly one recipient")
    sender_email = str(prepared.smtp.get("fromEmail") or "").strip().lower()
    sender_name = str(prepared.smtp.get("fromName") or "").strip()
    if not sender_email or "\r" in sender_email or "\n" in sender_email:
        raise ValueError("Governed SMTP sender is invalid")
    recipient = prepared.recipients[0]
    message = EmailMessage()
    message["Subject"] = prepared.message.subject
    message["From"] = formataddr((sender_name, sender_email)) if sender_name else sender_email
    message["To"] = recipient
    domain = sender_email.rsplit("@", 1)[-1]
    message["Message-ID"] = f"<kalp.{prepared.dispatch_id}@{domain}>"
    if prepared.message.text is not None:
        message.set_content(prepared.message.text)
    else:
        message.set_content("This message requires an HTML-capable email client.")
    if prepared.message.html is not None:
        message.add_alternative(prepared.message.html, subtype="html")
    return message


def handoff_prepared_email(
    prepared: PreparedEmailDelivery, *, timeout_seconds: float = 10.0,
    smtp_factory: Callable = smtplib.SMTP,
    smtp_ssl_factory: Callable = smtplib.SMTP_SSL,
) -> SMTPHandoffResult:
    """Perform one SMTP handoff. Callers persist the normalized result separately."""
    message = _message(prepared)
    smtp = prepared.smtp
    host = str(smtp.get("host") or "")
    port = int(smtp.get("port") or 0)
    encryption = str(smtp.get("encryption") or "").upper()
    client = None
    try:
        context = ssl.create_default_context()
        if encryption == "SSL":
            client = smtp_ssl_factory(host, port, timeout=timeout_seconds, context=context)
        elif encryption == "STARTTLS":
            client = smtp_factory(host, port, timeout=timeout_seconds)
            client.ehlo()
            if not client.has_extn("starttls"):
                return SMTPHandoffResult("terminal_failure", None, "starttls_unavailable")
            client.starttls(context=context)
            client.ehlo()
        else:
            return SMTPHandoffResult("terminal_failure", None, "encryption_invalid")
        username = smtp.get("username")
        if username:
            password = smtp.get("password")
            if not password:
                return SMTPHandoffResult("terminal_failure", None, "credential_missing")
            client.login(username, password)
        refused = client.send_message(message)
        if refused:
            return SMTPHandoffResult("terminal_failure", None, "recipient_refused")
        return SMTPHandoffResult("accepted", str(message["Message-ID"]), None)
    except smtplib.SMTPAuthenticationError:
        return SMTPHandoffResult("terminal_failure", None, "authentication_failed")
    except (ssl.SSLError, smtplib.SMTPNotSupportedError):
        return SMTPHandoffResult("terminal_failure", None, "tls_failed")
    except smtplib.SMTPRecipientsRefused:
        return SMTPHandoffResult("terminal_failure", None, "recipient_refused")
    except (TimeoutError, ConnectionError, OSError, smtplib.SMTPServerDisconnected):
        return SMTPHandoffResult("retryable_failure", None, "connection_failed")
    except smtplib.SMTPException:
        return SMTPHandoffResult("retryable_failure", None, "smtp_transient")
    finally:
        if client is not None:
            try:
                client.quit()
            except (OSError, smtplib.SMTPException):
                pass


def deliver_leased_dispatch(
    db: Session, *, settings: Settings, template_database, tenant_id: str,
    dispatch_id: str, attempt_id: str, lease_token: str,
    resolver: Callable | None = None, timeout_seconds: float = 10.0,
    smtp_factory: Callable = smtplib.SMTP,
    smtp_ssl_factory: Callable = smtplib.SMTP_SSL,
) -> dict:
    """Prepare, hand off, and persist one governed leased SMTP attempt."""
    prepared = prepare_leased_delivery(
        db, settings=settings, template_database=template_database, tenant_id=tenant_id,
        dispatch_id=dispatch_id, attempt_id=attempt_id, lease_token=lease_token,
        resolver=resolver,
    )
    result = handoff_prepared_email(
        prepared, timeout_seconds=timeout_seconds,
        smtp_factory=smtp_factory, smtp_ssl_factory=smtp_ssl_factory,
    )
    return complete_attempt(
        db, settings=settings, tenant_id=tenant_id, dispatch_id=dispatch_id,
        attempt_id=attempt_id, lease_token=lease_token, outcome=result.outcome,
        connection_source=prepared.connection_source,
        connection_id=prepared.connection_id,
        provider_message_id=result.provider_message_id,
        error_code=result.error_code,
    )
