from typing import Optional
from app.models.base import TimestampDocument


class CommerceManufacturer(TimestampDocument):
    name: str
    slug: str
    code: str
    description: Optional[str] = None
    status: str = "active"

    class Settings:
        name = "commerce_manufacturers"
