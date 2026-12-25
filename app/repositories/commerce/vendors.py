from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.vendors import CommerceVendor


async def list_vendors(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceVendor)
    items = await repo.list({})
    return [item.model_dump(by_alias=True) for item in items]


async def create_vendor(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommerceVendor)
    item = await repo.create(data)
    return item.model_dump(by_alias=True)
