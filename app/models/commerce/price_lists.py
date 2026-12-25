from typing import Optional
from pydantic import Field
from app.models.base import TimestampDocument


class CommercePriceList(TimestampDocument):
    name: str
    slug: str
    currency: str = "INR"
    customer_segment: Optional[str] = None
    description: Optional[str] = None
    status: str = "active"
    items: list[dict] = Field(default_factory=list)

    class Settings:
        name = "commerce_price_lists"


class CommercePriceListItem(TimestampDocument):
    price_list_id: str
    variant_id: str
    price_minor: int

    class Settings:
        name = "commerce_price_list_items"
