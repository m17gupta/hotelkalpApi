from datetime import UTC, datetime, timedelta
from typing import Any

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database


def _database(db_name: str):
    return get_runtime_motor_database(get_settings(), database_name=db_name)


_ensured_cart_indexes: set[str] = set()

async def ensure_cart_indexes(db_name: str) -> None:
    if db_name in _ensured_cart_indexes:
        return
    collection = _database(db_name)["commerce_carts"]
    await collection.create_index("activeKey", unique=True, sparse=True, name="commerce_cart_active_identity_unique")
    await collection.create_index([("status", 1), ("lastActivityAt", -1)], name="commerce_cart_lifecycle")
    await collection.create_index("purgeAt", expireAfterSeconds=0, name="commerce_cart_retention_ttl")
    _ensured_cart_indexes.add(db_name)


def _public(document: dict[str, Any] | None) -> dict[str, Any] | None:
    if document is None:
        return None
    result = dict(document)
    result["id"] = str(result.pop("_id"))
    return result


async def get_cart_by_session_id(db_name: str, session_id: str) -> dict[str, Any] | None:
    await ensure_cart_indexes(db_name)
    return _public(await _database(db_name)["commerce_carts"].find_one(
        {"sessionId": session_id, "status": {"$nin": ["converted", "merged"]}},
        sort=[("updatedAt", -1)],
    ))


async def get_cart_by_user_id(db_name: str, user_id: str) -> dict[str, Any] | None:
    await ensure_cart_indexes(db_name)
    return _public(await _database(db_name)["commerce_carts"].find_one(
        {"userId": user_id, "status": {"$nin": ["converted", "merged"]}},
        sort=[("updatedAt", -1)],
    ))


async def create_cart(db_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    await ensure_cart_indexes(db_name)
    document = dict(payload)
    now = datetime.now(UTC)
    document.setdefault("createdAt", now)
    document["updatedAt"] = now
    document.setdefault("lastActivityAt", now)
    document.setdefault("status", "active")
    document.setdefault("revision", 1)
    if document.get("userId"):
        document.setdefault("activeKey", f"user:{document['userId']}")
    elif document.get("sessionId"):
        document.setdefault("activeKey", f"session:{document['sessionId']}")
    collection = _database(db_name)["commerce_carts"]
    try:
        result = await collection.insert_one(document)
    except DuplicateKeyError:
        active_key = document.get("activeKey")
        if not active_key:
            raise
        existing = await collection.find_one({"activeKey": active_key})
        if not existing:
            raise
        return _public(existing)
    document["id"] = str(result.inserted_id)
    return document


async def update_cart(db_name: str, cart_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    await ensure_cart_indexes(db_name)
    update = {**payload, "updatedAt": datetime.now(UTC)}
    unset: dict[str, str] = {}
    for key in ("activeKey", "purgeAt"):
        if key in update and update[key] is None:
            update.pop(key)
            unset[key] = ""
    mutation: dict[str, Any] = {"$set": update}
    mutation["$inc"] = {"revision": 1}
    if unset:
        mutation["$unset"] = unset
    await _database(db_name)["commerce_carts"].update_one(
        {"_id": ObjectId(cart_id)}, mutation
    )
    return _public(await _database(db_name)["commerce_carts"].find_one({"_id": ObjectId(cart_id)}))


async def update_cart_if_revision(
    db_name: str, cart_id: str, payload: dict[str, Any], expected_revision: int
) -> dict[str, Any] | None:
    """Atomically mutate an active cart only when the caller observed its current revision."""
    await ensure_cart_indexes(db_name)
    update = {**payload, "updatedAt": datetime.now(UTC)}
    result = await _database(db_name)["commerce_carts"].find_one_and_update(
        {"_id": ObjectId(cart_id), "revision": expected_revision},
        {"$set": update, "$inc": {"revision": 1}},
        return_document=True,
    )
    return _public(result)


async def delete_cart_by_session_id(db_name: str, session_id: str) -> None:
    await _database(db_name)["commerce_carts"].delete_one({"sessionId": session_id})


async def get_cart_by_id(db_name: str, cart_id: str) -> dict[str, Any] | None:
    try:
        identifier: Any = ObjectId(cart_id)
    except Exception:
        identifier = cart_id
    return _public(await _database(db_name)["commerce_carts"].find_one({"_id": identifier}))


async def mark_and_list_abandoned_carts(
    db_name: str,
    *,
    inactivity_minutes: int,
    page: int,
    per_page: int,
) -> tuple[list[dict[str, Any]], int]:
    await ensure_cart_indexes(db_name)
    collection = _database(db_name)["commerce_carts"]
    now = datetime.now(UTC)
    cutoff = now - timedelta(minutes=inactivity_minutes)
    non_empty_items = [{"items": {"$exists": True}}, {"items": {"$ne": None}}, {"items": {"$ne": []}}]
    await collection.update_many(
        {
            "status": {"$in": [None, "active", "recovered"]},
            "$and": [
                *non_empty_items,
                {
                    "$or": [
                        {"lastActivityAt": {"$lte": cutoff}},
                        {"lastActivityAt": {"$exists": False}, "updatedAt": {"$lte": cutoff}},
                    ]
                },
            ],
        },
        {
            "$set": {
                "status": "abandoned",
                "abandonedAt": now,
                "updatedAt": now,
                "purgeAt": now + timedelta(days=90),
            }
        },
    )
    filters = {"status": "abandoned", "$and": non_empty_items}
    total = await collection.count_documents(filters)
    cursor = (
        collection.find(filters)
        .sort("abandonedAt", -1)
        .skip((page - 1) * per_page)
        .limit(per_page)
    )
    rows = await cursor.to_list(length=per_page)
    return [item for row in rows if (item := _public(row)) is not None], total
