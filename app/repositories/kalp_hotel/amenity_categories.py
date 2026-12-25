from bson import ObjectId
from datetime import datetime, UTC
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.amenity_categories import KalpHotelAmenityCategory


COLLECTION = "amenity_categories"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    doc["id"] = str(doc.pop("_id"))
    return doc


async def list_all(db_name: str) -> list[KalpHotelAmenityCategory]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[COLLECTION].find().sort("createdAt", -1)
    docs = await cursor.to_list(length=1000)
    return [KalpHotelAmenityCategory(**_map_id(doc)) for doc in docs]


async def get_by_id(db_name: str, id: str) -> KalpHotelAmenityCategory | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one({"_id": _to_object_id(id)})
    return KalpHotelAmenityCategory(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict) -> KalpHotelAmenityCategory:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    await db[COLLECTION].insert_one(doc)
    return KalpHotelAmenityCategory(**_map_id(doc))


async def update(db_name: str, id: str, data: dict) -> KalpHotelAmenityCategory | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data["updatedAt"] = datetime.now(UTC)
    await db[COLLECTION].update_one({"_id": _to_object_id(id)}, {"$set": data})
    return await get_by_id(db_name, id)


async def delete(db_name: str, id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].delete_one({"_id": _to_object_id(id)})
    return result.deleted_count > 0
