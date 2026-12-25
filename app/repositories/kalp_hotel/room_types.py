from fastapi import HTTPException
from app.repositories.kalp_hotel.compatibility import map_identity, identity_filter, storage_fields
from bson import ObjectId
from datetime import datetime, UTC
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.room_types import KalpHotelRoomType


COLLECTION = "room_types"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    return map_identity(doc)


async def list_all(db_name: str) -> list[KalpHotelRoomType]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[COLLECTION].find().sort("createdAt", -1)
    docs = await cursor.limit(10001).to_list(length=10001)
    if len(docs) > 10000: raise HTTPException(409, "Room inventory exceeds the 10,000-record safety limit.")
    return [KalpHotelRoomType(**_map_id(doc)) for doc in docs]


async def get_by_id(db_name: str, id: str) -> KalpHotelRoomType | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one(await identity_filter(db[COLLECTION], id))
    return KalpHotelRoomType(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict) -> KalpHotelRoomType:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelRoomType, data)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    await db[COLLECTION].insert_one(doc)
    return KalpHotelRoomType(**_map_id(doc))


async def update(db_name: str, id: str, data: dict) -> KalpHotelRoomType | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelRoomType, data)
    data["updatedAt"] = datetime.now(UTC)
    await db[COLLECTION].update_one(await identity_filter(db[COLLECTION], id), {"$set": data})
    return await get_by_id(db_name, id)


async def delete(db_name: str, id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].delete_one(await identity_filter(db[COLLECTION], id))
    return result.deleted_count > 0
