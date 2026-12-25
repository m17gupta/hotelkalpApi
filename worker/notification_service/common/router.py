import logging
from typing import Callable, Dict, Type, Any
from .events import BaseEvent

logger = logging.getLogger(__name__)

class EventRouter:
    """
    EventRouter maps event types to their respective handlers.
    """
    def __init__(self):
        self._handlers: Dict[str, Callable[[BaseEvent], Any]] = {}

    def register(self, event_type: str, handler: Callable[[BaseEvent], Any]) -> None:
        """
        Registers a handler function for a specific event type.
        """
        if event_type in self._handlers:
            logger.warning(f"Overwriting existing handler for event: {event_type}")
        self._handlers[event_type] = handler
        logger.info(f"Registered handler for: {event_type}")

    def get_handler(self, event_type: str) -> Callable[[BaseEvent], Any] | None:
        """
        Retrieves the handler for a given event type, or None if not registered.
        """
        return self._handlers.get(event_type)

    def route(self, event: BaseEvent) -> Any:
        """
        Routes the event to its registered handler.
        """
        handler = self.get_handler(event.event_type)
        if not handler:
            raise ValueError(f"No handler registered for event type: {event.event_type}")
        
        import inspect
        import asyncio

        result = handler(event)
        if inspect.iscoroutine(result):
            try:
                loop = asyncio.get_event_loop()
            except RuntimeError:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
            
            if loop.is_closed():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                
            return loop.run_until_complete(result)
        return result

# Shared global router instance
router = EventRouter()
