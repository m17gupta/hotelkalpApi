from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.categories import CommerceCategory


async def list_categories(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceCategory)
    items = await repo.list({})
    return [item.model_dump(by_alias=True) for item in items]


async def get_category_detail(db: Session, *, db_name: str, category_id: str) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceCategory)
    item = await repo.get(category_id)
    return item.model_dump(by_alias=True) if item else None


async def get_category_by_slug(db: Session, *, db_name: str, slug: str) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceCategory)
    item = await repo.find_one({"slug": slug})
    return item.model_dump(by_alias=True) if item else None


async def create_category(
    db: Session, *, tenant_slug: str, db_name: str, **data: Any
) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommerceCategory)
    item = await repo.create(data)
    return item.model_dump(by_alias=True)


async def update_category(
    db: Session, *, db_name: str, tenant_slug: str, category_id: str, **data: Any
) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceCategory)
    item = await repo.update(category_id, data)
    return item.model_dump(by_alias=True) if item else None


async def delete_category(db: Session, *, db_name: str, tenant_slug: str, category_id: str) -> bool:
    repo = MongoRepository(db_name, CommerceCategory)
    return await repo.delete(category_id)


async def delete_all_categories(db: Session, *, db_name: str, tenant_slug: str) -> int:
    repo = MongoRepository(db_name, CommerceCategory)
    return await repo.delete_many({})
