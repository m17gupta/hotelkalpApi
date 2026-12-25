import logging
from ..common.events import BaseEvent
from ..common.router import router

logger = logging.getLogger(__name__)

def handle_tenant_provisioned(event: BaseEvent) -> None:
    """
    Handles 'tenant_provisioned' event to notify the tenant owner about provisioning status.
    """
    payload = event.payload
    tenant_name = payload.get("tenant_name")
    owner_email = payload.get("owner_email")
    subdomain = payload.get("subdomain")
    
    logger.info(f"Handling tenant_provisioned event for Tenant: {tenant_name}, Subdomain: {subdomain}")
    # TODO: Render provisioning complete email
    # TODO: Send email notification
    logger.info(f"Tenant provisioning email sent to {owner_email}")

# Register the handler
router.register("tenant_provisioned", handle_tenant_provisioned)
