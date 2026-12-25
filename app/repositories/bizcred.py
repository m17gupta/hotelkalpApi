from datetime import datetime, UTC
from uuid import uuid4
from typing import Any

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.models.bizcred import BizCredBusiness


COLLECTION = "bizcred_businesses"


def _map_id(doc: dict | None) -> dict | None:
    if doc is None:
        return None
    doc["id"] = str(doc.pop("_id"))
    return doc


def _map_ids(docs: list[dict]) -> list[dict]:
    return [_map_id(doc) for doc in docs]


async def list_businesses(
    db_name: str,
    *,
    q: str | None = None,
    group: str | None = None,
) -> list[BizCredBusiness]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    filter_query: dict[str, Any] = {}
    if q:
        filter_query["$or"] = [
            {"name": {"$regex": q, "$options": "i"}},
            {"records.key": {"$regex": q, "$options": "i"}},
        ]
    if group:
        filter_query["records.group"] = group
    cursor = db[COLLECTION].find(filter_query).sort("createdAt", -1)
    docs = await cursor.to_list(length=1000)
    return [BizCredBusiness(**_map_id(doc)) for doc in docs]


async def get_business(db_name: str, *, business_id: str) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one({"_id": business_id})
    return BizCredBusiness(**_map_id(doc)) if doc else None


async def create_business(
    db_name: str,
    *,
    data: dict[str, Any],
) -> BizCredBusiness:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    now = datetime.now(tz=UTC)
    doc = {
        "_id": data["id"],
        "name": data.get("name", ""),
        "website": data.get("website", ""),
        "industry": data.get("industry", ""),
        "status": data.get("status", "Draft"),
        "owner": data.get("owner", ""),
        "environment": data.get("environment", ""),
        "contacts": data.get("contacts", []),
        "records": data.get("records", []),
        "settings": data.get("settings"),
        "favorite": data.get("favorite", False),
        "notes": data.get("notes", []),
        "activityLog": [],
        "createdAt": now,
        "updatedAt": now,
    }
    await db[COLLECTION].insert_one(doc)
    return BizCredBusiness(**_map_id(doc))


async def update_business(
    db_name: str,
    *,
    business_id: str,
    data: dict[str, Any],
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data["updatedAt"] = datetime.now(tz=UTC)
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id},
        {"$set": data},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None


async def delete_businesses(db_name: str, *, ids: list[str]) -> int:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].delete_many({"_id": {"$in": ids}})
    return result.deleted_count


async def add_record(
    db_name: str,
    *,
    business_id: str,
    record: dict[str, Any],
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id},
        {"$push": {"records": record}, "$set": {"updatedAt": datetime.now(tz=UTC)}},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None


async def update_record(
    db_name: str,
    *,
    business_id: str,
    record_id: str,
    data: dict[str, Any],
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    set_fields = {f"records.$.{k}": v for k, v in data.items()}
    set_fields["updatedAt"] = datetime.now(tz=UTC)
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id, "records.id": record_id},
        {"$set": set_fields},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None


async def delete_record(
    db_name: str,
    *,
    business_id: str,
    record_id: str,
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id},
        {"$pull": {"records": {"id": record_id}}, "$set": {"updatedAt": datetime.now(tz=UTC)}},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None


async def find_record(
    db_name: str,
    *,
    business_id: str,
    record_id: str,
) -> dict | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await db[COLLECTION].find_one(
        {"_id": business_id, "records.id": record_id},
        {"records.$": 1},
    )
    if doc and "records" in doc and len(doc["records"]) > 0:
        return doc["records"][0]
    return None


async def add_contact(
    db_name: str,
    *,
    business_id: str,
    contact: dict[str, Any],
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id},
        {"$push": {"contacts": contact}, "$set": {"updatedAt": datetime.now(tz=UTC)}},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None


async def delete_contact(
    db_name: str,
    *,
    business_id: str,
    email: str,
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id},
        {"$pull": {"contacts": {"email": email}}, "$set": {"updatedAt": datetime.now(tz=UTC)}},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None


async def update_settings(
    db_name: str,
    *,
    business_id: str,
    settings: dict[str, Any],
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id},
        {"$set": {"settings": settings, "updatedAt": datetime.now(tz=UTC)}},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None


async def update_favorite(
    db_name: str,
    *,
    business_id: str,
    favorite: bool,
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id},
        {"$set": {"favorite": favorite, "updatedAt": datetime.now(tz=UTC)}},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None


async def update_notes(
    db_name: str,
    *,
    business_id: str,
    notes: list[str],
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id},
        {"$set": {"notes": notes, "updatedAt": datetime.now(tz=UTC)}},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None


async def add_activity(
    db_name: str,
    *,
    business_id: str,
    message: str,
) -> BizCredBusiness | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    event = {"message": message, "at": datetime.now(tz=UTC).isoformat()}
    result = await db[COLLECTION].find_one_and_update(
        {"_id": business_id},
        {"$push": {"activityLog": event}, "$set": {"updatedAt": datetime.now(tz=UTC)}},
        return_document=True,
    )
    return BizCredBusiness(**_map_id(result)) if result else None
