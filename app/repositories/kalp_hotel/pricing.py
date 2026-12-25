from app.repositories.kalp_hotel.compatibility import map_identity, identity_filter, storage_fields
from bson import ObjectId
from datetime import datetime, UTC
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.pricing import KalpHotelPricing


COLLECTION = "pricing"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    return map_identity(doc)


async def list_all(db_name: str) -> list[KalpHotelPricing]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[COLLECTION].find().sort("createdAt", -1)
    docs = await cursor.to_list(length=1000)
    return [KalpHotelPricing(**_map_id(doc)) for doc in docs]


async def get_by_id(db_name: str, id: str) -> KalpHotelPricing | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one(await identity_filter(db[COLLECTION], id))
    return KalpHotelPricing(**_map_id(doc)) if doc else None


async def get_by_room_id(db_name: str, room_id: str) -> KalpHotelPricing | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one({"$or": [{"roomId": room_id}, {"room_id": room_id}]})
    return KalpHotelPricing(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict) -> KalpHotelPricing:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelPricing, data)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    await db[COLLECTION].insert_one(doc)
    return KalpHotelPricing(**_map_id(doc))


async def update(db_name: str, id: str, data: dict) -> KalpHotelPricing | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelPricing, data)
    data["updatedAt"] = datetime.now(UTC)
    await db[COLLECTION].update_one(await identity_filter(db[COLLECTION], id), {"$set": data})
    return await get_by_id(db_name, id)


async def delete(db_name: str, id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].delete_one(await identity_filter(db[COLLECTION], id))
    return result.deleted_count > 0
