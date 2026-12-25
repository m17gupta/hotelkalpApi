from typing import Optional
from app.models.base import TimestampDocument


class CommerceRefund(TimestampDocument):
    order_id: str
    payment_id: str
    amount_minor: int
    currency: str = "INR"
    reason: str
    reference: Optional[str] = None
    status: str = "processed"
    refunded_at: str
    recorded_by_user_id: str

    class Settings:
        name = "commerce_refunds"
