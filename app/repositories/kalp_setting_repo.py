from datetime import UTC, datetime
from typing import Any
from bson import ObjectId
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.db.mongo_serialization import serialize_mongo
from pymongo import ReturnDocument
from app.schemas.requests import VerticalCreate, VerticalUpdate

COLLECTION_NAME = "kalp_verticals"

async def get_verticals(db_name: str) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db[COLLECTION_NAME].find({}).sort("createdAt", -1)
    docs = await cursor.to_list(length=100)
    return [serialize_mongo(doc) for doc in docs]

async def get_vertical_by_id(db_name: str, vertical_id: str) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION_NAME].find_one({"_id": ObjectId(vertical_id)})
    return serialize_mongo(doc) if doc else None

async def create_vertical(db_name: str, vertical: VerticalCreate) -> dict[str, Any]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    vertical_dict = vertical.model_dump()
    vertical_dict["createdAt"] = datetime.now(UTC)
    vertical_dict["updatedAt"] = datetime.now(UTC)
    
    result = await db[COLLECTION_NAME].insert_one(vertical_dict)
    new_vertical = await db[COLLECTION_NAME].find_one({"_id": result.inserted_id})
    return serialize_mongo(new_vertical)

async def update_vertical(db_name: str, vertical_id: str, vertical: VerticalUpdate) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    vertical_dict = vertical.model_dump(exclude_unset=True)
    vertical_dict["updatedAt"] = datetime.now(UTC)
    
    result = await db[COLLECTION_NAME].find_one_and_update(
        {"_id": ObjectId(vertical_id)},
        {"$set": vertical_dict},
        return_document=ReturnDocument.AFTER
    )
    return serialize_mongo(result) if result else None

async def delete_vertical(db_name: str, vertical_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION_NAME].delete_one({"_id": ObjectId(vertical_id)})
    return result.deleted_count > 0
