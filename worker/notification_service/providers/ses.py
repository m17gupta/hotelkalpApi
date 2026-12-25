import logging
from .base import BaseProvider
from ..notifications.models import EmailPayload
from ..config.settings import settings
from ..common.connection_resolver import legacy_direct_delivery_allowed

logger = logging.getLogger(__name__)

class SESProvider(BaseProvider):
    """
    Delivers email notifications via AWS SES (Simple Email Service).
    """
    def send(self, payload: EmailPayload) -> bool:
        if not legacy_direct_delivery_allowed():
            logger.warning("Legacy SES delivery blocked code=legacy_direct_disabled")
            return False
        try:
            import boto3
            from botocore.exceptions import ClientError
        except ImportError:
            logger.error("boto3 package is not installed. Cannot use AWS SES.")
            return False

        try:
            # Initialize AWS SES client
            client_params = {"region_name": settings.aws_region}
            if settings.aws_access_key_id and settings.aws_secret_access_key:
                client_params["aws_access_key_id"] = settings.aws_access_key_id
                client_params["aws_secret_access_key"] = settings.aws_secret_access_key
                
            client = boto3.client("ses", **client_params)
            
            body = {"Html": {"Data": payload.html_content, "Charset": "UTF-8"}}
            if payload.text_content:
                body["Text"] = {"Data": payload.text_content, "Charset": "UTF-8"}
                
            sender = f"{payload.sender_name} <{payload.sender_email}>" if payload.sender_name else payload.sender_email

            response = client.send_email(
                Source=sender,
                Destination={"ToAddresses": payload.to_emails},
                Message={
                    "Subject": {"Data": payload.subject, "Charset": "UTF-8"},
                    "Body": body
                }
            )
            logger.info("Legacy SES delivery accepted code=provider_accepted")
            return True
        except ClientError:
            logger.error("Legacy SES delivery failed code=provider_rejected")
            return False
        except Exception:
            logger.error("Legacy SES delivery failed code=provider_failure")
            return False
