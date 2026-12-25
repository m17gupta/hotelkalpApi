from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.price_lists import CommercePriceList, CommercePriceListItem


async def list_price_lists(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommercePriceList)
    items = await repo.list({})
    return [item.model_dump(by_alias=True) for item in items]


async def create_price_list(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommercePriceList)
    item = await repo.create(data)
    return item.model_dump(by_alias=True)


async def create_price_list_item(
    db: Session, *, tenant_slug: str, db_name: str, **data: Any
) -> dict[str, Any]:
    item = await MongoRepository(db_name, CommercePriceListItem).create(data)
    return item.model_dump(by_alias=True)


async def update_price_list(db_name: str, *, price_list_id: str, data: dict[str, Any]) -> bool:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await mongo_db["commerce_price_lists"].update_one(
        {"_id": price_list_id},
        {"$set": data}
    )
    return result.matched_count > 0


async def delete_price_list(db_name: str, *, price_list_id: str) -> bool:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await mongo_db["commerce_price_lists"].delete_one(
        {"_id": price_list_id}
    )
    return result.deleted_count > 0
