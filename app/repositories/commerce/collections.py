from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.collections import CommerceCollection


async def list_collections(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceCollection)
    items = await repo.list({})
    return [item.model_dump(by_alias=True) for item in items]


async def create_collection(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommerceCollection)
    item = await repo.create(data)
    return item.model_dump(by_alias=True)
