from app.repositories.kalp_hotel.compatibility import map_identity, identity_filter, storage_fields
from bson import ObjectId
from datetime import datetime, UTC
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.bookings import KalpHotelBooking


COLLECTION = "bookings"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    return map_identity(doc)


async def list_all(db_name: str) -> list[KalpHotelBooking]:
    # List and detail must honor the same authenticated property selection.
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[COLLECTION].find().sort("createdAt", -1)
    docs = await cursor.to_list(length=None)
    return [KalpHotelBooking(**_map_id(doc)) for doc in docs]


async def get_by_id(db_name: str, id: str) -> KalpHotelBooking | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one(await identity_filter(db[COLLECTION], id))
    return KalpHotelBooking(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict, *, session=None) -> KalpHotelBooking:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelBooking, data)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    await db[COLLECTION].insert_one(doc, **({"session": session} if session is not None else {}))
    return KalpHotelBooking(**_map_id(doc))


async def update(db_name: str, id: str, data: dict) -> KalpHotelBooking | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelBooking, data)
    data["updatedAt"] = datetime.now(UTC)
    await db[COLLECTION].update_one(await identity_filter(db[COLLECTION], id), {"$set": data})
    return await get_by_id(db_name, id)


async def delete(db_name: str, id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].delete_one(await identity_filter(db[COLLECTION], id))
    return result.deleted_count > 0


async def list_by_customer(db_name: str, customer_id: str) -> list[KalpHotelBooking]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[COLLECTION].find({"$or": [{"customerId": customer_id}, {"customer_id": customer_id}]}).sort("createdAt", -1)
    docs = await cursor.to_list(length=1000)
    return [KalpHotelBooking(**_map_id(doc)) for doc in docs]
