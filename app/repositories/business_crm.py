from __future__ import annotations

import re
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from bson import ObjectId
from pymongo import ReturnDocument


from app.core.config import get_settings
from app.db import mongo


def _id_candidates(value: str) -> list[str | ObjectId]:
    candidates: list[str | ObjectId] = [value]
    if ObjectId.is_valid(value):
        candidates.append(ObjectId(value))
    return candidates


def _serialize(document: dict[str, Any]) -> dict[str, Any]:
    payload = dict(document)
    payload["id"] = str(payload.pop("_id"))
    payload.pop("_createFingerprint", None)
    payload.pop("_staffAccess", None)
    payload.pop("_importReceipt", None)
    return payload


async def create_receipt(db_name: str, identity: str) -> dict | None:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    return await database["business_crm_contacts"].find_one({"_id": identity})


async def find_duplicate(db_name: str, data: dict) -> dict | None:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    query = _duplicate_query(data)
    if data.get("entity_type") == "company":
        query = {"entity_type": "company", "name": {"$regex": "^" + re.escape(data["name"].strip()) + "$", "$options": "i"}}
    return await database["business_crm_contacts"].find_one(query) if query else None

async def count_contacts(db_name: str) -> int:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    return await database["business_crm_contacts"].count_documents({})

SYSTEM_CATEGORIES=({"id":"customers","name":"Customers","system":True},{"id":"leads","name":"Leads","system":True},{"id":"uncategorized","name":"Uncategorized","system":True})
VERTICAL_CATEGORIES = {
    "hotel": (("hotel-guests", "Guests"), ("hotel-corporate", "Corporate contacts")),
    "real_estate": (("property-buyers", "Buyers"), ("property-owners", "Property owners"), ("property-partners", "Property partners")),
    "commerce": (("retail-customers", "Retail customers"), ("wholesale-customers", "Wholesale customers")),
    "travel": (("travellers", "Travellers"), ("travel-corporate", "Corporate clients"), ("travel-partners", "Travel partners")),
}
ALL_SYSTEM_CATEGORIES = (*SYSTEM_CATEGORIES, *({"id": key, "name": name, "system": True} for rows in VERTICAL_CATEGORIES.values() for key, name in rows))

async def list_categories(db_name:str, verticals=())->list[dict[str,Any]]:
    database=mongo.get_runtime_motor_database(get_settings(),database_name=db_name);custom=[_serialize(row) for row in await database["business_crm_categories"].find({}).sort("name",1).to_list(200)];counts={row["id"]:0 for row in SYSTEM_CATEGORIES}
    async for contact in database["business_crm_contacts"].find({}, {"category_id":1}):
        key=str(contact.get("category_id") or "uncategorized");counts[key]=counts.get(key,0)+1
    enabled = {key for vertical in verticals for key, _ in VERTICAL_CATEGORIES.get(vertical, ())}
    defaults = [row for row in ALL_SYSTEM_CATEGORIES if row in SYSTEM_CATEGORIES or row["id"] in enabled or counts.get(row["id"])]
    return[{**row,"count":counts.get(row["id"],0)} for row in[*defaults,*custom]]
async def category_exists(db_name:str,category_id:str)->bool:
    if category_id in{row["id"] for row in ALL_SYSTEM_CATEGORIES}:return True
    database=mongo.get_runtime_motor_database(get_settings(),database_name=db_name);return await database["business_crm_categories"].find_one({"_id":{"$in":_id_candidates(category_id)}}) is not None
async def create_category(db_name:str,*,tenant_slug:str,name:str)->dict[str,Any]:
    database=mongo.get_runtime_motor_database(get_settings(),database_name=db_name);normalized=" ".join(name.split()).casefold()
    if normalized in{row["name"].casefold() for row in ALL_SYSTEM_CATEGORIES} or await database["business_crm_categories"].find_one({"normalizedName":normalized}):raise ValueError("A CRM category already uses this name.")
    now=datetime.now(UTC);document={"_id":ObjectId(),"tenant_slug":tenant_slug,"name":" ".join(name.split()),"normalizedName":normalized,"system":False,"createdAt":now,"updatedAt":now};await database["business_crm_categories"].insert_one(document);return{**_serialize(document),"count":0}

def _duplicate_query(row:dict[str,Any])->dict[str,Any]|None:
    choices=[]
    if row.get("email"):choices.append({"emailNormalized":str(row["email"]).strip().casefold()})
    if row.get("phone"):choices.append({"phoneNormalized":re.sub(r"\D","",str(row["phone"]))})
    return{"$or":choices,"entity_type":{"$ne":"company"}} if choices else None
async def count_new_contacts(db_name:str,rows:list[dict[str,Any]])->int:
    database=mongo.get_runtime_motor_database(get_settings(),database_name=db_name);seen:set[str]=set();total=0
    for row in rows:
        identity=str(row.get("email") or "").strip().casefold() or re.sub(r"\D","",str(row.get("phone") or ""))
        if identity and identity in seen:continue
        if identity:seen.add(identity)
        query=_duplicate_query(row)
        if not query or await database["business_crm_contacts"].find_one(query) is None:total+=1
    return total
async def import_receipt(db_name: str, key: str) -> dict | None:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    return await database["business_crm_imports"].find_one({"_id": key})


async def save_import_plan(db_name: str, receipt: dict) -> None:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    await database["business_crm_imports"].insert_one(receipt)


async def import_contacts(db_name: str, *, tenant_slug: str, receipt: dict) -> dict:
    """Resume the existing import receipt using stable row IDs; never overwrite."""
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    rows = sorted(receipt["plan"], key=lambda item: item.get("data", {}).get("entity_type") != "company")
    for item in rows:
        if item["status"] != "imported":
            continue
        existing = await database["business_crm_contacts"].find_one({"_id": item["contact_id"]})
        if existing:
            if existing.get("_importReceipt") != receipt["checksum"]:
                raise ValueError("An import row identity could not be confirmed. Review the saved records.")
            continue
        if await find_duplicate(db_name, item["data"]):
            raise ValueError("A matching record was added after preview. This import needs reconciliation; no existing record was overwritten.")
        await create_contact(db_name, tenant_slug=tenant_slug, data={**item["data"], "_id": item["contact_id"],
            "_importReceipt": receipt["checksum"], "source": "import"})
    results = [{k: v for k, v in item.items() if k != "data"} for item in receipt["plan"]]
    return {"imported": sum(row["status"] == "imported" for row in results),
            "duplicates": sum(row["status"] == "duplicate" for row in results), "results": results, "replayed": False}


async def complete_import(db_name: str, key: str, result: dict) -> None:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    await database["business_crm_imports"].update_one({"_id": key}, {"$set": {"status": "complete", "result": result}})


async def selected_contacts(db_name: str, ids: list[str]) -> dict[str, dict]:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    candidates = [candidate for value in ids for candidate in _id_candidates(value)]
    rows = await database["business_crm_contacts"].find({"_id": {"$in": candidates}}).to_list(500)
    return {str(row["_id"]): _serialize(row) for row in rows}


async def list_contacts(
    db_name: str,
    *,
    stage: str | None = None,
    search: str | None = None,
) -> list[dict[str, Any]]:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    query: dict[str, Any] = {}
    if stage:
        query["stage"] = stage
    if search:
        expression = {"$regex": re.escape(search), "$options": "i"}
        query["$or"] = [
            {"name": expression},
            {"email": expression},
            {"phone": expression},
            {"organization": expression},
        ]
    cursor = database["business_crm_contacts"].find(query).sort("updatedAt", -1)
    return [_serialize(document) for document in await cursor.to_list(length=500)]


async def get_contact(db_name: str, *, contact_id: str) -> dict[str, Any] | None:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    for candidate in _id_candidates(contact_id):
        document = await database["business_crm_contacts"].find_one({"_id": candidate})
        if document is not None:
            return _serialize(document)
    return None


async def create_contact(
    db_name: str,
    *,
    tenant_slug: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    now = datetime.now(UTC)
    document = {
        "_id": ObjectId(),
        "tenant_slug": tenant_slug,
        "sampleData": False,
        "createdAt": now,
        "updatedAt": now,
        **data,
    }
    if data.get("email"): document["emailNormalized"] = str(data["email"]).strip().casefold()
    if data.get("phone"): document["phoneNormalized"] = re.sub(r"\D", "", str(data["phone"]))
    await database["business_crm_contacts"].insert_one(document)
    return _serialize(document)



async def update_contact(
    db_name: str,
    *,
    contact_id: str,
    data: dict[str, Any],
    expected_stamp: Any = None,
) -> dict[str, Any] | None:
    database = mongo.get_runtime_motor_database(get_settings(), database_name=db_name)
    changes = {**data, "updatedAt": datetime.now(UTC)}
    for field, normalized in (("email", "emailNormalized"), ("phone", "phoneNormalized")):
        if field in data:
            value = str(data[field] or "").strip()
            changes[normalized] = value.casefold() if field == "email" else re.sub(r"\D", "", value)
    for candidate in _id_candidates(contact_id):
        query = {"_id": candidate}
        if expected_stamp is not None:
            query["updatedAt"] = expected_stamp
        document = await database["business_crm_contacts"].find_one_and_update(
            query,
            {"$set": changes},
            return_document=ReturnDocument.AFTER,
        )
        if document is not None:
            return _serialize(document)
    return None
