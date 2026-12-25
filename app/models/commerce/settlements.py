from typing import Optional
from app.models.base import TimestampDocument


class CommerceSettlement(TimestampDocument):
    settlement_number: str
    provider: str
    settlement_reference: Optional[str] = None
    currency: str = "INR"
    status: str = "reported"
    payments_minor: int = 0
    refunds_minor: int = 0
    fees_minor: int = 0
    adjustments_minor: int = 0
    net_minor: int = 0
    reported_at: str
    reconciled_at: Optional[str] = None
    closed_at: Optional[str] = None
    notes: Optional[str] = None
    created_by_user_id: str
    closed_by_user_id: Optional[str] = None

    class Settings:
        name = "commerce_settlements"


class CommerceSettlementEntry(TimestampDocument):
    settlement_id: str
    entry_type: str
    payment_id: Optional[str] = None
    refund_id: Optional[str] = None
    amount_minor: int
    label: Optional[str] = None
    notes: Optional[str] = None

    class Settings:
        name = "commerce_settlement_entries"
