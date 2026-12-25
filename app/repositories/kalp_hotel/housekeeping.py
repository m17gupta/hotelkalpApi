from app.repositories.kalp_hotel.task_history import tracked_create, update_task, delete_untracked
from app.repositories.kalp_hotel.compatibility import map_identity, identity_filter, storage_fields
from bson import ObjectId
from datetime import datetime, UTC
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.housekeeping import KalpHotelHousekeeping


COLLECTION = "housekeeping"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    return map_identity(doc)


async def list_all(db_name: str) -> list[KalpHotelHousekeeping]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[COLLECTION].find({}, {"taskHistory":0}).sort("createdAt", -1)
    docs = await cursor.to_list(length=1000)
    return [KalpHotelHousekeeping(**_map_id(doc)) for doc in docs]


async def get_by_id(db_name: str, id: str) -> KalpHotelHousekeeping | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one(await identity_filter(db[COLLECTION], id))
    return KalpHotelHousekeeping(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict, *, tracked=False, actor_id=None) -> KalpHotelHousekeeping:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelHousekeeping, data)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    tracked_create(doc,tracked,actor_id)
    await db[COLLECTION].insert_one(doc)
    return KalpHotelHousekeeping(**_map_id(doc))


async def update(db_name: str, id: str, data: dict, *, expected_revision=None, actor_id=None) -> KalpHotelHousekeeping | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    collection=db[COLLECTION]
    data=storage_fields(KalpHotelHousekeeping,data)
    data['updatedAt']=datetime.now(UTC)
    doc=await update_task(collection,await identity_filter(collection,id),data,expected_revision,actor_id)
    return KalpHotelHousekeeping(**_map_id(doc)) if doc else None


async def delete(db_name: str, id: str) -> bool:
    db=get_runtime_motor_database(get_settings(),database_name=db_name)
    collection=db[COLLECTION]
    return await delete_untracked(collection,await identity_filter(collection,id))


async def delete_by_room_number(db_name: str, room_number: str) -> bool:
    db=get_runtime_motor_database(get_settings(),database_name=db_name)
    return await delete_untracked(db[COLLECTION],{'$or':[{'roomNumber':room_number},{'room_number':room_number}]},many=True)


async def delete_by_floor(db_name: str, floor: int) -> bool:
    db=get_runtime_motor_database(get_settings(),database_name=db_name)
    return await delete_untracked(db[COLLECTION],{'floor':floor},many=True)
