from app.services.kalp_hotel.inventory_lock import serialized_inventory
from app.services.kalp_hotel.room_attributes import validate_type
from app.repositories.kalp_hotel import room_types as repo


async def list_all(db_name: str) -> list[dict]:
    items = await repo.list_all(db_name)
    return [(item.model_dump(by_alias=True, exclude={"images"}) | {"roomAttributesVersion": 1,"mediaInDetail":True}) for item in items]


async def get_by_id(db_name: str, id: str) -> dict | None:
    item = await repo.get_by_id(db_name, id)
    return (item.model_dump(by_alias=True) | {"roomAttributesVersion": 1}) if item else None


@serialized_inventory
async def create(db_name: str, data: dict) -> dict:
    await validate_type(db_name, data)
    item = await repo.create(db_name, data)
    return (item.model_dump(by_alias=True) | {"roomAttributesVersion": 1})


@serialized_inventory
async def update(db_name: str, id: str, data: dict) -> dict | None:
    existing = await repo.get_by_id(db_name, id)
    if not existing: return None
    await validate_type(db_name, data, existing)
    item = await repo.update(db_name, id, data)
    return (item.model_dump(by_alias=True) | {"roomAttributesVersion": 1}) if item else None


@serialized_inventory
async def delete(db_name: str, id: str) -> bool:
    from fastapi import HTTPException
    from app.core.config import get_settings
    from app.db.hotel_scope import get_hotel_database
    db = get_hotel_database(get_settings(), database_name=db_name)
    query = {'$or': [{'roomTypeId': id}, {'room_type_id': id}]}
    for collection in ['rooms', 'bookings', 'pricing_rules']:
        if await db[collection].find_one(query):
            raise HTTPException(409, 'This room type is referenced by rooms, bookings or pricing rules. Keep it to preserve those records.')
    return await repo.delete(db_name, id)
