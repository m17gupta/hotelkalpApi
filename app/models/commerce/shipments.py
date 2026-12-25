from typing import Any, Optional
from app.models.base import TimestampDocument


class CommerceShipment(TimestampDocument):
    fulfillment_id: str
    carrier: str
    service_level: Optional[str] = None
    tracking_number: str
    status: str = "shipped"
    shipped_at: Optional[str] = None
    delivered_at: Optional[str] = None
    metadata_json: dict[str, Any] = {}

    class Settings:
        name = "commerce_shipments"
