from typing import Optional
from app.models.base import TimestampDocument


class CommerceStockLedgerEntry(TimestampDocument):
    warehouse_id: str
    variant_id: str
    entry_type: str
    quantity_delta: int
    balance_after: int
    reserved_after: int = 0
    reference_type: Optional[str] = None
    reference_id: Optional[str] = None
    notes: Optional[str] = None
    recorded_by_user_id: str

    class Settings:
        name = "commerce_stock_ledger_entries"
