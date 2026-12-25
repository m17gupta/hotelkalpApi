from typing import Any

from app.models.base import TimestampDocument


class CommerceAttributeSet(TimestampDocument):
    name: str
    slug: str | None = None
    key: str | None = None
    description: str | None = None
    appliesTo: str = "product"
    attribute_ids: list[str] = []
    attributes: list[dict[str, Any]] = []
    vertical_bindings: list[str] = []
    status: str = "active"
    locked: bool = True

    class Settings:
        name = "commerce_attribute_sets"
