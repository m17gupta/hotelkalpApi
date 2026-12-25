import re
from datetime import UTC, datetime
from typing import Any
from bson import ObjectId
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.db.mongo_serialization import serialize_mongo


def _slugify(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = text.strip("-")
    return text or "untitled"


def _map_id(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    doc["id"] = str(doc.get("_id"))
    doc.pop("_id", None)
    return doc


async def list_forms(db_name: str) -> list[dict[str, Any]]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = db["forms"].find({}).sort("createdAt", -1)
    docs = await cursor.to_list(length=1000)
    return [serialize_mongo(doc) for doc in docs]


async def get_form(db_name: str, form_id: str) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = None
    if ObjectId.is_valid(form_id):
        doc = await db["forms"].find_one({"_id": ObjectId(form_id)})
    if not doc:
        doc = await db["forms"].find_one({"$or": [
            {"document_key": form_id},
            {"id": form_id},
            {"name": {"$regex": f"^{re.escape(form_id)}$", "$options": "i"}}
        ]})
    return serialize_mongo(doc)


async def create_form(db_name: str, tenant_slug: str, data: dict[str, Any]) -> dict[str, Any]:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data["tenant_slug"] = tenant_slug
    base_slug = _slugify(data.get("name", "untitled"))
    doc_key = base_slug
    counter = 1
    while await db["forms"].find_one({"tenant_slug": tenant_slug, "document_key": doc_key}):
        counter += 1
        doc_key = f"{base_slug}-{counter}"
    data["document_key"] = doc_key
    data["createdAt"] = datetime.now(tz=UTC)
    data["updatedAt"] = datetime.now(tz=UTC)
    result = await db["forms"].insert_one(data)
    data["id"] = str(result.inserted_id)
    return serialize_mongo(data)

async def update_form(db_name: str, form_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    data["updatedAt"] = datetime.now(tz=UTC)
    
    # Strip id fields from update data
    data.pop("id", None)
    data.pop("_id", None)
    
    try:
        oid = ObjectId(form_id)
        query = {"_id": oid}
    except Exception:
        query = {"_id": form_id}
        
    result = await db["forms"].find_one_and_update(
        query,
        {"$set": data},
        return_document=True
    )

    doc = serialize_mongo(result)

    await db["site_pages"].update_many(
        {"content.props.form.id": form_id},
        {
            "$set": {
                "content.$[section].props.form": doc
            }
        },
        array_filters=[
            {"section.props.form.id": form_id}
        ]
    )

    return doc

async def delete_form(db_name: str, form_id: str) -> bool:
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    try:
        oid = ObjectId(form_id)
        query = {"_id": oid}
    except Exception:
        query = {"_id": form_id}
    result = await db["forms"].delete_one(query)
    return result.deleted_count > 0
