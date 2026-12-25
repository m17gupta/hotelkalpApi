import json
import logging
from ..common.events import BaseEvent
from ..common.router import router
from ..repositories.outbox_repository import OutboxRepository

logger = logging.getLogger(__name__)

class EventDispatcher:
    """
    EventDispatcher decodes raw message payloads and dispatches them to matching handlers.
    """
    def __init__(self, repository: OutboxRepository = None):
        self.repository = repository or OutboxRepository()

    def dispatch_raw_message(self, raw_message: str) -> bool:
        """
        Parses raw JSON string, turns it into a BaseEvent, routes it,
        and updates the outbox event status in the database to 'processed' or 'failed'.
        Returns True if handled successfully, False otherwise.
        """
        event_id = None
        try:
            data = json.loads(raw_message)
            if isinstance(data, dict):
                event_id = data.get("event_id")
                
            event = BaseEvent(**data)
            logger.info(f"Dispatching event: ID={event.event_id}, Type={event.event_type}")

            # Evidence-only hook. It is deliberately non-blocking and has no
            # authority to create a dispatch, resolve recipients, or send.
            self.repository.observe_email_automations(event.event_id, event.tenant_id)
            router.route(event)
            
            if event_id:
                self.repository.mark_as_sent([event_id])
            return True
        except json.JSONDecodeError:
            logger.error("Notification event rejected code=invalid_json")
            return False
        except Exception:
            logger.error("Notification event failed code=notification_handler_failed event_id=%s", event_id)
            if event_id:
                self.repository.mark_as_failed([event_id], "notification_handler_failed")
            return False
