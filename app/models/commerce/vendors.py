from typing import Optional
from app.models.base import TimestampDocument


class CommerceVendor(TimestampDocument):
    name: str
    slug: str
    code: str
    description: Optional[str] = None
    contact_name: Optional[str] = None
    contact_email: Optional[str] = None
    contact_phone: Optional[str] = None
    status: str = "active"

    class Settings:
        name = "commerce_vendors"
