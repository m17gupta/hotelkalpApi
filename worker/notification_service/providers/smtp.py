import logging
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from .base import BaseProvider
from ..notifications.models import EmailPayload
from app.core.config import get_settings
from app.services.smtp_verification import validate_smtp_target
from ..common.connection_resolver import legacy_direct_delivery_allowed

logger = logging.getLogger(__name__)


class SMTPProvider(BaseProvider):
    """
    Delivers email notifications via SMTP, using tenant-specific
    SMTP settings passed in from MongoDB (business_blueprints.smtpDetails).
    """

    def _normalize_smtp(self, smtp: dict) -> dict:
        """
        Normalizes the Mongo-stored smtpDetails document
        (host, port, username, password, fromEmail, fromName, encryption)
        into the keys used internally by this provider.
        """
        encryption = (smtp.get("encryption") or "").strip().upper()
        port = int(smtp.get("port") or 587)

        return {
            "host": smtp.get("host"),
            "port": port,
            "username": smtp.get("username"),
            "password": smtp.get("password"),
            "from_email": smtp.get("fromEmail") or smtp.get("from_email") or smtp.get("username"),
            "from_name": smtp.get("fromName") or smtp.get("from_name"),
            "use_ssl": encryption == "SSL" or port == 465,
            "use_tls": encryption in ("TLS", "STARTTLS") or port == 587,
        }

    def send(self, payload: EmailPayload, smtp: dict) -> bool:
        if not legacy_direct_delivery_allowed():
            logger.warning("Legacy SMTP delivery blocked code=legacy_direct_disabled")
            return False
        if not smtp:
            logger.error("No SMTP configuration provided; cannot send email.")
            return False

        cfg = self._normalize_smtp(smtp)

        if not cfg["host"] or not cfg["port"]:
            logger.error("SMTP configuration is missing host/port.")
            return False

        try:
            validate_smtp_target(
                str(cfg["host"]), int(cfg["port"]),
                private_allowlist=get_settings().email_smtp_private_hosts,
            )
            msg = MIMEMultipart("alternative")
            msg["Subject"] = payload.subject

            sender_email = payload.sender_email or cfg.get("from_email")
            sender_name = payload.sender_name or cfg.get("from_name")
            sender = f"{sender_name} <{sender_email}>" if sender_name else sender_email

            msg["From"] = sender
            msg["To"] = ", ".join(payload.to_emails)
            if payload.reply_to:
                msg["Reply-To"] = payload.reply_to

            if payload.text_content:
                msg.attach(MIMEText(payload.text_content, "plain"))
            if payload.html_content:
                msg.attach(MIMEText(payload.html_content, "html"))

            server_class = smtplib.SMTP_SSL if cfg["use_ssl"] else smtplib.SMTP

            with server_class(cfg["host"], cfg["port"], timeout=10) as server:
                if not cfg["use_ssl"] and cfg["use_tls"]:
                    server.ehlo()
                    if not server.has_extn("starttls"):
                        logger.error("Legacy SMTP delivery blocked code=starttls_unavailable")
                        return False
                    server.starttls(context=ssl.create_default_context())
                    server.ehlo()
                if cfg.get("username") and cfg.get("password"):
                    server.login(cfg["username"], cfg["password"])

                server.sendmail(sender_email, payload.to_emails, msg.as_string())

            logger.info("Email successfully sent via SMTP.")
            return True
        except ValueError:
            logger.error("Legacy SMTP delivery blocked code=target_blocked")
            return False
        except smtplib.SMTPAuthenticationError:
            logger.error("Legacy SMTP delivery failed code=authentication_failed")
            return False
        except (ssl.SSLError, smtplib.SMTPNotSupportedError):
            logger.error("Legacy SMTP delivery failed code=tls_failed")
            return False
        except (OSError, smtplib.SMTPException):
            logger.error("Legacy SMTP delivery failed code=connection_failed")
            return False
