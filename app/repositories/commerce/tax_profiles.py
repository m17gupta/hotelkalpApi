from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.tax_profiles import CommerceTaxProfile


async def list_tax_profiles(db: Session, *, tenant_slug: str, db_name: str) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceTaxProfile)
    items = await repo.list({})
    return [item.model_dump(by_alias=True) for item in items]


async def create_tax_profile(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommerceTaxProfile)
    item = await repo.create(data)
    return item.model_dump(by_alias=True)


async def update_tax_profile(db_name: str, *, tax_profile_id: str, data: dict[str, Any]) -> bool:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await mongo_db["commerce_tax_profiles"].update_one(
        {"_id": tax_profile_id},
        {"$set": data}
    )
    return result.matched_count > 0


async def delete_tax_profile(db_name: str, *, tax_profile_id: str) -> bool:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await mongo_db["commerce_tax_profiles"].delete_one(
        {"_id": tax_profile_id}
    )
    return result.deleted_count > 0
