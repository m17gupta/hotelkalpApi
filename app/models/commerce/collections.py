from typing import Optional
from app.models.base import TimestampDocument


class CommerceCollection(TimestampDocument):
    name: str
    slug: str
    description: Optional[str] = None
    status: str = "active"
    sort_order: int = 0

    class Settings:
        name = "commerce_collections"
