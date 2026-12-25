from typing import Optional
from app.models.base import TimestampDocument


class CommerceCategory(TimestampDocument):
    name: str
    slug: str
    type: str
    parentId: Optional[str] = None
    description: str = ""
    pageStatus: str = "published"
    bannerImageUrl: Optional[str] = ""
    metaTitle: Optional[str] = ""
    metaDescription: Optional[str] = ""
    templateKey: Optional[str] = "category-sidebar"
    productTemplateKey: Optional[str] = "product-split"
    attributeSetIds: list[str] = []
    productTypeKeys: list[str] = []

    class Settings:
        name = "commerce_categories"
