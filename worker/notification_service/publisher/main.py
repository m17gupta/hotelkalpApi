import time
import logging
import sys
from .outbox_publisher import OutboxPublisher

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)

logger = logging.getLogger("outbox_publisher_main")

def start_publisher():
    """
    Main loop to run the Outbox Publisher daemon.
    """
    logger.info("Starting Outbox Publisher process...")
    publisher = OutboxPublisher()
    
    try:
        while True:
            published_count = publisher.publish_pending_events()
            # If we processed events, loop faster, otherwise back off
            sleep_time = 0.1 if published_count > 0 else 2.0
            time.sleep(sleep_time)
    except KeyboardInterrupt:
        logger.info("Outbox Publisher process stopped by user.")
    except Exception:
        logger.critical("Publisher stopped code=publisher_unhandled_failure")
        sys.exit(1)

if __name__ == "__main__":
    start_publisher()
