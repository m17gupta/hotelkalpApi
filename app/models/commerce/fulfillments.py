from typing import Optional
from app.models.base import TimestampDocument


class CommerceFulfillment(TimestampDocument):
    order_id: str
    warehouse_id: Optional[str] = None
    fulfillment_number: str
    status: str = "pending_pick"
    created_by_user_id: str
    packed_at: Optional[str] = None
    shipped_at: Optional[str] = None
    delivered_at: Optional[str] = None

    class Settings:
        name = "commerce_fulfillments"


class CommerceFulfillmentLine(TimestampDocument):
    fulfillment_id: str
    order_line_id: str
    variant_id: str
    quantity: int

    class Settings:
        name = "commerce_fulfillment_lines"
