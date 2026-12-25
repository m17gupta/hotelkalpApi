from typing import Any, Optional
from pydantic import field_validator
from app.models.base import TimestampDocument


class CommerceProduct(TimestampDocument):
    name: str
    slug: str
    sku: Optional[str] = None
    description: Optional[str] = None
    status: str = "active"
    type: str = "physical"
    catalogDisplay: dict[str, Any] | None = None
    categoryIds: list[str] = []
    attributeSetIds: list[str] = []
    categorySlugs: list[str] = []
    attributeSetSlugs: list[str] = []
    pricing: dict[str, Any] = {}
    options: list[dict[str, Any]] = []
    productAttributes: list[dict[str, Any]] = []
    gallery: list[dict[str, Any]] = []
    primaryImageId: Optional[str] = None
    primaryCategoryId: Optional[str] = None
    relatedProductIds: list[str] = []
    templateKey: Optional[str] = None
    formId: Optional[str] = None
    price: float = 0.0
    weight: Optional[float] = None
    manufacturer: Optional[dict[str, Any] | str] = None
    tags: list[str] = []
    vendorId: Optional[str] = None
    collectionIds: list[str] = []
    seoTitle: Optional[str] = None
    seoDescription: Optional[str] = None
    rating: Optional[float] = 0.0
    reviewCount: Optional[int] = 0

    model_config = {"extra": "allow"}

    @field_validator("gallery", mode="before")
    @classmethod
    def normalize_legacy_gallery(cls, value: Any) -> list[dict[str, Any]]:
        """Keep legacy media-id arrays readable while writes converge on objects."""
        if not isinstance(value, list):
            return []
        return [item if isinstance(item, dict) else {"id": str(item)} for item in value if item]

    class Settings:
        name = "commerce_products"


class CommerceVariant(TimestampDocument):
    productId: str
    sku: str
    title: str

    @field_validator("productId", mode="before")
    @classmethod
    def normalize_product_id(cls, value: Any) -> str:
        return str(value) if value is not None else ""

    price: float = 0.0
    stock: int = 0
    compareAtPrice: Optional[float] = None
    weight: Optional[float] = None
    imageId: Optional[str] = None
    status: str = "active"
    currency: str = "INR"
    optionValues: dict[str, Any] = {}
    attributeValues: list[dict[str, Any]] = []

    class Settings:
        name = "commerce_variants"
