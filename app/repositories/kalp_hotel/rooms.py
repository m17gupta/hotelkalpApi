from fastapi import HTTPException
from app.repositories.kalp_hotel.compatibility import map_identity, identity_filter, storage_fields
from bson import ObjectId
from datetime import datetime, UTC
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.rooms import KalpHotelRoom


COLLECTION = "rooms"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    return map_identity(doc)


async def list_all(db_name: str, room_type_id: str | None = None) -> list[KalpHotelRoom]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    query = {}
    if room_type_id:
        conditions = [{"roomTypeId": room_type_id}, {"room_type_id": room_type_id}]
        try:
            oid = ObjectId(room_type_id)
            conditions.extend([{"roomTypeId": oid}, {"room_type_id": oid}])
        except Exception:
            pass
        query["$or"] = conditions
    cursor = db[COLLECTION].find(query).sort("room_number", 1)
    docs = await cursor.limit(10001).to_list(length=10001)
    if len(docs) > 10000: raise HTTPException(409, "Room inventory exceeds the 10,000-record safety limit.")
    return [KalpHotelRoom(**_map_id(doc)) for doc in docs]


async def get_by_id(db_name: str, id: str) -> KalpHotelRoom | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one(await identity_filter(db[COLLECTION], id))
    return KalpHotelRoom(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict) -> KalpHotelRoom:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelRoom, data)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    await db[COLLECTION].insert_one(doc)
    return KalpHotelRoom(**_map_id(doc))


async def update(db_name: str, id: str, data: dict) -> KalpHotelRoom | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelRoom, data)
    data["updatedAt"] = datetime.now(UTC)
    await db[COLLECTION].update_one(await identity_filter(db[COLLECTION], id), {"$set": data})
    return await get_by_id(db_name, id)


async def delete(db_name: str, id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].delete_one(await identity_filter(db[COLLECTION], id))
    return result.deleted_count > 0


async def delete_by_floor(db_name: str, floor: str) -> int:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].delete_many({"floor": floor})
    return result.deleted_count
