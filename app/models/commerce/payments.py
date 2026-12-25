from typing import Optional
from app.models.base import TimestampDocument


class CommercePayment(TimestampDocument):
    order_id: str
    amount_minor: int
    currency: str = "INR"
    provider: Optional[str] = None
    payment_method: str
    status: str = "captured"
    reference: Optional[str] = None
    notes: Optional[str] = None
    received_at: str
    recorded_by_user_id: str

    class Settings:
        name = "commerce_payments"
