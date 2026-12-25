import sys
import logging

# Ensure handlers are imported to register themselves with the global router
from .handlers import (
    order_created,
    user_registered,
    tenant_provisioned,
    form_submissions,
    observation_only,
)

from .worker.main import start_worker

logger = logging.getLogger("notification_service_main")

if __name__ == "__main__":
    logger.info("Initializing Notification Service...")
    start_worker()
