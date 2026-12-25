from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.brands import CommerceBrand


async def list_brands(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceBrand)
    items = await repo.list({})
    return [item.model_dump(by_alias=True) for item in items]


async def get_brand_detail(db: Session, *, db_name: str, brand_id: str) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceBrand)
    item = await repo.get(brand_id)
    return item.model_dump(by_alias=True) if item else None


async def create_brand(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommerceBrand)
    item = await repo.create(data)
    return item.model_dump(by_alias=True)


async def update_brand(
    db: Session, *, db_name: str, tenant_slug: str, brand_id: str, **data: Any
) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceBrand)
    item = await repo.update(brand_id, data)
    return item.model_dump(by_alias=True) if item else None


async def delete_brand(db: Session, *, db_name: str, tenant_slug: str, brand_id: str) -> bool:
    repo = MongoRepository(db_name, CommerceBrand)
    return await repo.delete(brand_id)
