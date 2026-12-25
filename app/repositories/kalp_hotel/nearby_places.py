from app.repositories.kalp_hotel.compatibility import map_identity, identity_filter, storage_fields, collection_name
from bson import ObjectId
from datetime import datetime, UTC
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.nearby_places import KalpHotelNearbyPlace


COLLECTION = "nearby_places"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    return map_identity(doc)


async def list_all(db_name: str) -> list[KalpHotelNearbyPlace]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[await collection_name(db, "nearby", COLLECTION)].find().sort("createdAt", -1)
    docs = await cursor.to_list(length=1000)
    return [KalpHotelNearbyPlace(**_map_id(doc)) for doc in docs]


async def get_by_id(db_name: str, id: str) -> KalpHotelNearbyPlace | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[await collection_name(db, "nearby", COLLECTION)].find_one(await identity_filter(db[await collection_name(db, "nearby", COLLECTION)], id))
    return KalpHotelNearbyPlace(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict) -> KalpHotelNearbyPlace:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelNearbyPlace, data)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    await db[await collection_name(db, "nearby", COLLECTION)].insert_one(doc)
    return KalpHotelNearbyPlace(**_map_id(doc))


async def update(db_name: str, id: str, data: dict) -> KalpHotelNearbyPlace | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelNearbyPlace, data)
    data["updatedAt"] = datetime.now(UTC)
    await db[await collection_name(db, "nearby", COLLECTION)].update_one(await identity_filter(db[await collection_name(db, "nearby", COLLECTION)], id), {"$set": data})
    return await get_by_id(db_name, id)


async def delete(db_name: str, id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[await collection_name(db, "nearby", COLLECTION)].delete_one(await identity_filter(db[await collection_name(db, "nearby", COLLECTION)], id))
    return result.deleted_count > 0
