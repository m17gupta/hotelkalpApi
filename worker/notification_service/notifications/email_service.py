import logging
import os
from typing import Dict, Any
from jinja2 import Environment, FileSystemLoader
from .models import EmailPayload
from ..providers.smtp import SMTPProvider
from ..providers.ses import SESProvider
from ..providers.sendgrid import SendGridProvider
from ..config.settings import settings

logger = logging.getLogger(__name__)

class EmailService:
    """
    EmailService manages rendering templates and routing email delivery to the selected provider.
    """
    def __init__(self):
        template_dir = os.path.join(os.path.dirname(__file__), "templates")
        self.jinja_env = Environment(loader=FileSystemLoader(template_dir))
        
        # Initialize providers
        self.smtp_provider = SMTPProvider()
        self.ses_provider = SESProvider()
        self.sendgrid_provider = SendGridProvider()

    def render_template(self, template_name: str, context: Dict[str, Any]) -> str:
        """
        Renders a Jinja2 template with the given context.
        """
        try:
            template = self.jinja_env.get_template(template_name)
            return template.render(context)
        except Exception:
            logger.error("Legacy email template render failed code=template_render_failed")
            raise

    def send_email(self, payload: EmailPayload, provider_name: str = "smtp") -> bool:
        """
        Sends email payload using the requested provider.
        """
        logger.info(f"Sending email to {payload.to_emails} via {provider_name}")
        
        # Fill in defaults if not specified
        if not payload.sender_email:
            payload.sender_email = settings.default_sender_email
        if not payload.sender_name:
            payload.sender_name = settings.default_sender_name

        if provider_name == "smtp":
            return self.smtp_provider.send(payload)
        elif provider_name == "ses":
            return self.ses_provider.send(payload)
        elif provider_name == "sendgrid":
            return self.sendgrid_provider.send(payload)
        else:
            logger.error("Unknown legacy email provider code=provider_unknown; falling back to SMTP")
            return self.smtp_provider.send(payload)
