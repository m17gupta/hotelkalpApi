from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.warehouses import CommerceWarehouse


async def list_warehouses(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceWarehouse)
    items = await repo.list({})
    return [item.model_dump(by_alias=True) for item in items]


async def create_warehouse(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommerceWarehouse)
    item = await repo.create(data)
    return item.model_dump(by_alias=True)


async def update_warehouse(db_name: str, *, warehouse_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceWarehouse)
    item = await repo.update(warehouse_id, data)
    return item.model_dump(by_alias=True) if item else None


async def delete_warehouse(db_name: str, *, warehouse_id: str) -> bool:
    repo = MongoRepository(db_name, CommerceWarehouse)
    return await repo.delete(warehouse_id)
