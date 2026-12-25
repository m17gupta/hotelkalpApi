from app.repositories.kalp_hotel.task_history import tracked_create, update_task, delete_untracked
from app.repositories.kalp_hotel.compatibility import map_identity, identity_filter, storage_fields, collection_name
from bson import ObjectId
from datetime import datetime, UTC
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.maintenance import KalpHotelMaintenance


COLLECTION = "kalp_hotel_maintenance"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    return map_identity(doc)


async def list_all(db_name: str) -> list[KalpHotelMaintenance]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[await collection_name(db, "maintenance", COLLECTION)].find({}, {"taskHistory":0}).sort("createdAt", -1)
    docs = await cursor.to_list(length=1000)
    return [KalpHotelMaintenance(**_map_id(doc)) for doc in docs]


async def get_by_id(db_name: str, id: str) -> KalpHotelMaintenance | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[await collection_name(db, "maintenance", COLLECTION)].find_one(await identity_filter(db[await collection_name(db, "maintenance", COLLECTION)], id))
    return KalpHotelMaintenance(**_map_id(doc)) if doc else None


async def create(db_name: str, data: dict, *, tracked=False, actor_id=None) -> KalpHotelMaintenance:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data = storage_fields(KalpHotelMaintenance, data)
    now = datetime.now(UTC)
    doc = {"_id": ObjectId(), **data, "createdAt": now, "updatedAt": now}
    tracked_create(doc,tracked,actor_id)
    await db[await collection_name(db, "maintenance", COLLECTION)].insert_one(doc)
    return KalpHotelMaintenance(**_map_id(doc))


async def update(db_name: str, id: str, data: dict, *, expected_revision=None, actor_id=None) -> KalpHotelMaintenance | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    collection=db[await collection_name(db, "maintenance", COLLECTION)]
    data=storage_fields(KalpHotelMaintenance,data)
    data['updatedAt']=datetime.now(UTC)
    doc=await update_task(collection,await identity_filter(collection,id),data,expected_revision,actor_id)
    return KalpHotelMaintenance(**_map_id(doc)) if doc else None


async def delete(db_name: str, id: str) -> bool:
    db=get_runtime_motor_database(get_settings(),database_name=db_name)
    collection=db[await collection_name(db, "maintenance", COLLECTION)]
    return await delete_untracked(collection,await identity_filter(collection,id))
