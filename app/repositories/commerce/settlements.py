from typing import Any
from datetime import datetime
from sqlalchemy.orm import Session


async def list_settlements(
    db: Session, *, tenant_slug: str, db_name: str
) -> list[dict[str, Any]]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    cursor = mongo_db["commerce_settlements"].find({}).sort("createdAt", -1)
    items = await cursor.to_list(length=100)
    for item in items:
        item["id"] = str(item["_id"])
    return items


async def get_settlement_detail(
    db: Session, *, tenant_slug: str, db_name: str, settlement_id: str
) -> dict[str, Any] | None:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    from bson import ObjectId
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await mongo_db["commerce_settlements"].find_one({"_id": ObjectId(settlement_id)})
    if doc:
        doc["id"] = str(doc["_id"])
    return doc


async def create_settlement(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    now = datetime.now()
    settlement_number = f"STL-{now.strftime('%Y%m%d%H%M%S')}"
    doc = {
        **data,
        "settlement_number": settlement_number,
        "reported_at": now.isoformat(),
        "createdAt": now,
        "updatedAt": now,
    }
    result = await mongo_db["commerce_settlements"].insert_one(doc)
    doc["id"] = str(result.inserted_id)
    return doc


async def update_settlement_status(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    from bson import ObjectId
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    settlement_id = data.pop("settlement_id")
    status = data.pop("status")
    now = datetime.now()
    updates: dict[str, Any] = {"status": status, "updatedAt": now}
    if status == "reconciled":
        updates["reconciled_at"] = now.isoformat()
    elif status == "closed":
        updates["closed_at"] = now.isoformat()
        updates["closed_by_user_id"] = data.get("actor_user_id")
    await mongo_db["commerce_settlements"].update_one(
        {"_id": ObjectId(settlement_id)},
        {"$set": updates}
    )
    return {"success": True}
