from app.repositories.kalp_hotel.compatibility import storage_fields
from bson import ObjectId
from datetime import datetime, UTC
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.customers import KalpHotelCustomer


COLLECTION = "hotel_guests"
# Existing Hotel-only profiles remain readable in place. Authenticated customer
# accounts must never become editable Hotel profiles through the legacy fallback.
LEGACY_GUEST = {'firstName': {'$exists': True}, 'tenant_id': {'$exists': False},
                'role': {'$exists': False}, 'hashed_password': {'$exists': False}}


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    doc["id"] = str(doc.pop("_id"))
    return doc


async def list_all(db_name: str) -> list[KalpHotelCustomer]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    return [KalpHotelCustomer(**_map_id(doc)) for doc in await list_documents(db)]


async def list_documents(db):
    docs = await db[COLLECTION].find().sort('createdAt', -1).limit(1001).to_list(length=1001)
    legacy = await db['customers'].find(LEGACY_GUEST).sort('createdAt', -1).limit(1001).to_list(length=1001)
    if len(docs) > 1000 or len(legacy) > 1000:
        raise HTTPException(409, 'Guest dataset exceeds the supported limit. Use a scoped guest search before continuing.')
    known = {str(doc['_id']) for doc in docs}
    docs += [doc for doc in legacy if str(doc['_id']) not in known]
    return docs


async def get_by_id(db_name: str, id: str) -> KalpHotelCustomer | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one({"_id": _to_object_id(id)})
    if not doc:
        doc = await db['customers'].find_one(LEGACY_GUEST | {'_id': _to_object_id(id)})
    return KalpHotelCustomer(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict) -> KalpHotelCustomer:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelCustomer, data)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    await db[COLLECTION].insert_one(doc)
    return KalpHotelCustomer(**_map_id(doc))


async def update(db_name: str, id: str, data: dict) -> KalpHotelCustomer | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelCustomer, data)
    data["updatedAt"] = datetime.now(UTC)
    own = await db[COLLECTION].find_one({'_id': _to_object_id(id)})
    target = COLLECTION if own else 'customers'
    query = {'_id': _to_object_id(id)} | ({} if own else LEGACY_GUEST)
    await db[target].update_one(query, {"$set": data})
    return await get_by_id(db_name, id)


async def delete(db_name: str, id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    own = await db[COLLECTION].find_one({'_id': _to_object_id(id)})
    target = COLLECTION if own else 'customers'
    query = {'_id': _to_object_id(id)} | ({} if own else LEGACY_GUEST)
    result = await db[target].delete_one(query)
    return result.deleted_count > 0
