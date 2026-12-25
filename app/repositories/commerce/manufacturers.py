from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.manufacturers import CommerceManufacturer


async def list_manufacturers(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceManufacturer)
    items = await repo.list({})
    return [item.model_dump(by_alias=True) for item in items]


async def get_manufacturer_detail(db: Session, *, db_name: str, manufacturer_id: str) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceManufacturer)
    item = await repo.get(manufacturer_id)
    return item.model_dump(by_alias=True) if item else None


async def create_manufacturer(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommerceManufacturer)
    item = await repo.create(data)
    return item.model_dump(by_alias=True)


async def update_manufacturer(
    db: Session, *, db_name: str, tenant_slug: str, manufacturer_id: str, **data: Any
) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceManufacturer)
    item = await repo.update(manufacturer_id, data)
    return item.model_dump(by_alias=True) if item else None


async def delete_manufacturer(db: Session, *, db_name: str, tenant_slug: str, manufacturer_id: str) -> bool:
    repo = MongoRepository(db_name, CommerceManufacturer)
    return await repo.delete(manufacturer_id)
