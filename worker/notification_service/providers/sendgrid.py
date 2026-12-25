import logging
from .base import BaseProvider
from ..notifications.models import EmailPayload
from ..config.settings import settings
from ..common.connection_resolver import legacy_direct_delivery_allowed

logger = logging.getLogger(__name__)

class SendGridProvider(BaseProvider):
    """
    Delivers email notifications via SendGrid.
    """
    def send(self, payload: EmailPayload) -> bool:
        if not legacy_direct_delivery_allowed():
            logger.warning("Legacy SendGrid delivery blocked code=legacy_direct_disabled")
            return False
        if not settings.sendgrid_api_key:
            logger.error("SendGrid API key not set in configurations.")
            return False
            
        try:
            from sendgrid import SendGridAPIClient
            from sendgrid.helpers.mail import Mail
        except ImportError:
            logger.error("sendgrid package is not installed. Cannot use SendGrid provider.")
            return False

        try:
            message = Mail(
                from_email=(payload.sender_email, payload.sender_name),
                to_emails=payload.to_emails,
                subject=payload.subject,
                html_content=payload.html_content,
                plain_text_content=payload.text_content
            )
            sg = SendGridAPIClient(settings.sendgrid_api_key)
            response = sg.send(message)
            
            if response.status_code in (200, 201, 202):
                logger.info("Legacy SendGrid delivery accepted code=provider_accepted")
                return True
            else:
                logger.error("Legacy SendGrid delivery failed code=provider_rejected")
                return False
        except Exception:
            logger.error("Legacy SendGrid delivery failed code=provider_failure")
            return False
