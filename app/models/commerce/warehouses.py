from typing import Optional
from app.models.base import TimestampDocument


class CommerceWarehouse(TimestampDocument):
    name: str
    slug: str
    code: str
    city: Optional[str] = None
    country: Optional[str] = None
    status: str = "active"
    is_default: bool = False

    class Settings:
        name = "commerce_warehouses"


class CommerceWarehouseStock(TimestampDocument):
    warehouse_id: str
    variant_id: str
    on_hand_quantity: int = 0
    reserved_quantity: int = 0
    low_stock_threshold: int = 0

    class Settings:
        name = "commerce_warehouse_stocks"
