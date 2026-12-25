import time
import logging
import sys
from .base import BaseWorker
from .dispatcher import EventDispatcher
from ..common.redis import redis_client
from ..common.constants import NOTIFICATION_QUEUE_NAME
from ..common.db import db_session_context
from app.core.config import get_settings
from app.db.mongo import get_runtime_mongo_database
from app.services.email_delivery_worker import process_due_dispatches

# Ensure handlers are imported to register themselves with the global router
from ..handlers import (
    order_created,
    user_registered,
    tenant_provisioned,
    form_submissions,
    observation_only,
)

logger = logging.getLogger(__name__)

class NotificationWorker(BaseWorker):
    """
    Worker class that continuously polls Redis queue and dispatches events.
    """
    def __init__(self):
        super().__init__()
        self.dispatcher = EventDispatcher()

    def run(self) -> None:
        logger.info(f"Listening on queue: {NOTIFICATION_QUEUE_NAME}")
        
        while self.running:
            try:
                # Use block pop with a timeout (e.g. 2 seconds) to avoid CPU burning
                result = redis_client.blpop(NOTIFICATION_QUEUE_NAME, timeout=2)
                if result:
                    _, raw_message = result
                    logger.info("Received new event from queue.")
                    self.dispatcher.dispatch_raw_message(raw_message)
                settings = get_settings()
                if settings.email_delivery_worker_enabled:
                    with db_session_context() as db:
                        outcomes = process_due_dispatches(
                            db, settings=settings,
                            template_database=get_runtime_mongo_database(settings),
                        )
                    if outcomes:
                        logger.info("Governed email batch processed count=%s", len(outcomes))
            except Exception:
                logger.error("Notification worker loop failed code=worker_loop_failed")
                time.sleep(5)  # Back off on error

def start_worker():
    """
    Initializes and starts the notification worker process.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)]
    )
    
    worker = NotificationWorker()
    try:
        worker.start()
    except KeyboardInterrupt:
        worker.stop()
        logger.info("Notification worker stopped.")

if __name__ == "__main__":
    start_worker()
