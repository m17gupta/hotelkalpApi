import json
import logging
from ..common.redis import redis_client
from ..common.constants import NOTIFICATION_QUEUE_NAME
from ..repositories.outbox_repository import OutboxRepository

logger = logging.getLogger(__name__)

class OutboxPublisher:
    """
    OutboxPublisher fetches pending events from DB and publishes them to Redis.
    """
    def __init__(self, repository: OutboxRepository = None):
        self.repository = repository or OutboxRepository()

    def publish_pending_events(self) -> int:
        """
        Polls for pending events, writes them to Redis queue, and updates DB status to processing.
        Returns the number of published events.
        """
        # Reclaim any outbox events that got stuck in 'processing' status (e.g. due to worker crash)
        try:
            reclaimed = self.repository.reclaim_stuck_events(timeout_seconds=300)
            if reclaimed > 0:
                logger.info(f"Reclaimed {reclaimed} stuck outbox events back to pending.")
        except Exception:
            logger.error("Outbox reclaim failed code=outbox_reclaim_failed")

        pending_events = self.repository.get_pending_events(limit=50)
        if not pending_events:
            return 0
            
        event_ids = [e["event_id"] for e in pending_events]
        self.repository.mark_as_processing(event_ids)
        
        published_ids = []
        for event in pending_events:
            try:
                # Push serialized event to Redis List queue
                redis_client.rpush(NOTIFICATION_QUEUE_NAME, json.dumps(event))
                published_ids.append(event["event_id"])
            except Exception:
                logger.error("Outbox publish failed code=outbox_publish_failed event=%s", event.get("event_id"))
                self.repository.mark_as_failed([event["event_id"]], str(e))
                
        if published_ids:
            logger.info(f"Successfully published {len(published_ids)} events to Redis queue.")
            
        return len(published_ids)
