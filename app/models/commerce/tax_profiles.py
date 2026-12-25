from typing import Any, Optional
from app.models.base import TimestampDocument


class CommerceTaxProfile(TimestampDocument):
    name: str
    code: str
    description: Optional[str] = None
    prices_include_tax: bool = False
    rules: list[dict[str, Any]] = []
    status: str = "active"

    class Settings:
        name = "commerce_tax_profiles"
