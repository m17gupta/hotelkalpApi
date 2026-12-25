from typing import Optional
from app.models.base import TimestampDocument


class CommerceInvoice(TimestampDocument):
    order_id: str
    customer_id: str
    invoice_number: str
    status: str = "issued"
    currency: str = "INR"
    subtotal_minor: int = 0
    discount_minor: int = 0
    tax_minor: int = 0
    total_minor: int = 0
    issued_at: str
    issued_by_user_id: str

    class Settings:
        name = "commerce_invoices"
