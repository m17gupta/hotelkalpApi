from app.repositories.kalp_hotel.compatibility import storage_fields, map_identity
from bson import ObjectId
from datetime import datetime, UTC
from pymongo import ASCENDING
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.hotel_settings import KalpHotelSettings


COLLECTION = "hotel_settings"


def _to_object_id(id_str: str) -> ObjectId | str:
    try:
        return ObjectId(id_str)
    except Exception:
        return id_str


def _map_id(doc: dict) -> dict:
    return map_identity(doc)


async def get_first(db_name: str) -> KalpHotelSettings | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await business_profile(db)
    return KalpHotelSettings(**_map_id(doc)) if doc else None


async def business_profile(db):
    canonical = await db[COLLECTION].find_one({'_id':'business'})
    if canonical: return canonical
    legacy = await db[COLLECTION].find_one({'_property_id':{'$exists':False}},sort=[('createdAt',ASCENDING),('_id',ASCENDING)])
    if legacy: return legacy
    historical = await db[COLLECTION].find({}).limit(2).to_list(length=2)
    return historical[0] if len(historical)==1 else None


async def create(db_name: str, data: dict) -> KalpHotelSettings:
    return await upsert(db_name,data)


async def delete(db_name: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    existing = await business_profile(db)
    if not existing:
        return False
    result = await db[COLLECTION].delete_one({"_id": existing["_id"]})
    return result.deleted_count > 0


async def upsert(db_name: str, data: dict) -> KalpHotelSettings:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    existing = await business_profile(db) or {}
    values = {k:v for k,v in existing.items() if k not in {'_id','_property_id','id'}}
    values.update(storage_fields(KalpHotelSettings,data))
    values['updatedAt']=datetime.now(UTC)
    values.setdefault('createdAt',values['updatedAt'])
    await db[COLLECTION].update_one({'_id':'business'},{'$set':values},upsert=True)
    return KalpHotelSettings(**_map_id({'_id':'business',**values}))
