from datetime import UTC, datetime
from typing import Any

from bson import ObjectId

from app.db.mongo import get_runtime_motor_database


async def update_metadata(
    settings,
    *,
    database_name: str,
    media_id: str,
    changes: dict[str, Any],
) -> dict[str, Any] | None:
    """Update the selected Business's Media Asset metadata.

    The caller supplies an Authority-resolved database name. Browser headers and
    provider credentials are deliberately outside this service contract.
    """
    if not ObjectId.is_valid(media_id):
        return None

    object_id = ObjectId(media_id)
    db = get_runtime_motor_database(settings, database_name=database_name)
    if not await db["media"].find_one({"_id": object_id, "visibility": {"$ne": "private"}, "category": {"$ne": "customer"}}):
        return None

    update: dict[str, Any] = {"updatedAt": datetime.now(tz=UTC)}
    field_map = {
        "filename": "filename",
        "altText": "alt",
        "foldername": "foldername",
        "isWatermark": "isWatermark",
        "tags": "tags",
    }
    for contract_field, stored_field in field_map.items():
        if contract_field in changes:
            update[stored_field] = changes[contract_field]

    await db["media"].update_one({"_id": object_id}, {"$set": update})
    return await db["media"].find_one({"_id": object_id})
