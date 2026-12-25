from typing import Optional
from app.models.base import TimestampDocument


class CommerceReturn(TimestampDocument):
    order_id: str
    return_number: str
    status: str = "requested"
    reason_summary: Optional[str] = None
    notes: Optional[str] = None
    inventory_restocked: bool = False
    requested_at: str
    approved_at: Optional[str] = None
    received_at: Optional[str] = None
    closed_at: Optional[str] = None
    created_by_user_id: str
    closed_by_user_id: Optional[str] = None

    class Settings:
        name = "commerce_returns"


class CommerceReturnLine(TimestampDocument):
    return_id: str
    order_line_id: str
    variant_id: str
    quantity: int
    resolution_type: str
    replacement_variant_id: Optional[str] = None
    restock_on_receive: bool = True
    line_amount_minor: int = 0
    notes: Optional[str] = None

    class Settings:
        name = "commerce_return_lines"
