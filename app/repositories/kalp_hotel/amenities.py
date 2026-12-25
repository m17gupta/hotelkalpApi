from app.repositories.kalp_hotel.compatibility import map_identity, identity_filter, storage_fields
from bson import ObjectId
from datetime import datetime, UTC
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.amenities import KalpHotelAmenity


COLLECTION = "amenities"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    return map_identity(doc)


async def list_all(db_name: str) -> list[KalpHotelAmenity]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[COLLECTION].find().sort("createdAt", -1)
    docs = await cursor.to_list(length=1000)
    items = [KalpHotelAmenity(**_map_id(doc)) for doc in docs]
    order = await db['hotel_display_order'].find_one({'_id': 'amenities'}) or {}
    positions = {id: index for index, id in enumerate(order.get('ids', []))}
    return sorted(items, key=lambda item: positions.get(str(item.id), len(positions)))


async def order_state(db_name):
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    return await db['hotel_display_order'].find_one({'_id': 'amenities'}) or {'revision': 0}


async def reorder(db_name, ids, revision):
    from fastapi import HTTPException
    from pymongo.errors import DuplicateKeyError
    from app.services.kalp_hotel.inventory_calendar import operational
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    existing = [str(item.id) for item in await list_all(db_name) if operational(item.model_dump(by_alias=True))]
    if len(ids) != len(set(ids)) or set(ids) != set(existing):
        raise HTTPException(409, 'Amenities changed. Reload the full list before reordering.')
    value = {'ids': ids, 'revision': revision + 1}
    try:
        if revision == 0:
            await db['hotel_display_order'].insert_one({'_id': 'amenities', **value})
        else:
            result = await db['hotel_display_order'].update_one({'_id': 'amenities', 'revision': revision}, {'$set': value})
            if not result.matched_count:
                raise HTTPException(409, 'Amenity order changed. Reload before saving.')
    except DuplicateKeyError:
        raise HTTPException(409, 'Amenity order changed. Reload before saving.') from None
    return value


async def get_by_id(db_name: str, id: str) -> KalpHotelAmenity | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one(await identity_filter(db[COLLECTION], id))
    return KalpHotelAmenity(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict) -> KalpHotelAmenity:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelAmenity, data)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    await db[COLLECTION].insert_one(doc)
    return KalpHotelAmenity(**_map_id(doc))


async def update(db_name: str, id: str, data: dict) -> KalpHotelAmenity | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelAmenity, data)
    data["updatedAt"] = datetime.now(UTC)
    await db[COLLECTION].update_one(await identity_filter(db[COLLECTION], id), {"$set": data})
    return await get_by_id(db_name, id)


async def delete(db_name: str, id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].delete_one(await identity_filter(db[COLLECTION], id))
    return result.deleted_count > 0
