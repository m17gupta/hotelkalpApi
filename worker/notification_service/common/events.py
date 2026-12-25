from typing import Any, Dict
from pydantic import BaseModel, Field

class BaseEvent(BaseModel):
    """
    Base class representing an event consumed from the message broker/outbox.
    """
    event_id: str = Field(..., description="Unique identifier for the event")
    event_type: str = Field(..., description="Type/Name of the event")
    tenant_id: str = Field(..., description="Tenant scope of the event")
    timestamp: str = Field(..., description="ISO timestamp of when event occurred")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Event data payload")
