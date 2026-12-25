from datetime import datetime
from typing import Optional
from app.models.base import TimestampDocument


class CommerceCoupon(TimestampDocument):
    code: str
    description: Optional[str] = None
    discount_type: str = "percentage"
    discount_value: float = 0
    discount_value_minor: Optional[int] = None
    minimum_subtotal_minor: int = 0
    maximum_discount_minor: Optional[int] = None
    applicable_category_ids: list[str] = []
    applicable_variant_ids: list[str] = []
    applicable_product_ids: list[str] = []
    excluded_product_ids: list[str] = []
    currency: str = "INR"
    starts_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    max_total_uses: Optional[int] = None
    used_count: int = 0
    max_uses_per_user: int = 1
    new_users_only: bool = False
    first_order_only: bool = False
    user_ids: list[str] = []
    status: str = "active"

    class Settings:
        name = "commerce_coupons"
