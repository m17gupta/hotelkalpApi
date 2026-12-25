from typing import Optional
from app.models.base import TimestampDocument


class CommerceOrder(TimestampDocument):
    customer_id: str
    price_list_id: Optional[str] = None
    tax_profile_id: Optional[str] = None
    coupon_code: Optional[str] = None
    coupon_id: Optional[str] = None
    coupon: Optional[dict] = None
    pricing: Optional[dict] = None
    status: str = "placed"
    currency: str = "INR"
    subtotal_minor: int = 0
    discount_minor: int = 0
    tax_minor: int = 0
    total_minor: int = 0
    payment_status: str = "pending"
    paid_minor: int = 0
    refunded_minor: int = 0
    balance_minor: int = 0
    invoice_number: Optional[str] = None
    invoice_issued_at: Optional[str] = None
    inventory_reserved: bool = False
    placed_at: Optional[str] = None

    class Settings:
        name = "commerce_orders"


class CommerceOrderLine(TimestampDocument):
    order_id: str
    product_id: str
    variant_id: str
    allocated_warehouse_id: Optional[str] = None
    quantity: int
    fulfilled_quantity: int = 0
    unit_price_minor: int
    line_total_minor: int

    class Settings:
        name = "commerce_order_lines"
