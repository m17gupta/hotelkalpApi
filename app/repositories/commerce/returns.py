from typing import Any
from datetime import datetime
from sqlalchemy.orm import Session


async def list_returns(
    db: Session, *, tenant_slug: str, db_name: str, order_id: str | None = None
) -> list[dict[str, Any]]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    filters: dict[str, Any] = {}
    if order_id:
        filters["order_id"] = order_id
    cursor = mongo_db["commerce_returns"].find(filters).sort("createdAt", -1)
    items = await cursor.to_list(length=100)
    for item in items:
        item["id"] = str(item["_id"])
    return items


async def get_return_detail(
    db: Session, *, tenant_slug: str, db_name: str, return_id: str
) -> dict[str, Any] | None:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    from bson import ObjectId
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await mongo_db["commerce_returns"].find_one({"_id": ObjectId(return_id)})
    if doc:
        doc["id"] = str(doc["_id"])
    return doc


async def create_return(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    now = datetime.now()
    return_number = f"RET-{now.strftime('%Y%m%d%H%M%S')}"
    doc = {
        **data,
        "return_number": return_number,
        "status": "requested",
        "requested_at": now.isoformat(),
        "inventory_restocked": False,
        "createdAt": now,
        "updatedAt": now,
    }
    result = await mongo_db["commerce_returns"].insert_one(doc)
    doc["id"] = str(result.inserted_id)
    return doc


async def update_return_status(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    from bson import ObjectId
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    return_id = data.pop("return_id")
    status = data.pop("status")
    now = datetime.now()
    updates: dict[str, Any] = {"status": status, "updatedAt": now}
    if status == "approved":
        updates["approved_at"] = now.isoformat()
    elif status == "received":
        updates["received_at"] = now.isoformat()
    elif status == "completed":
        updates["closed_at"] = now.isoformat()
        updates["closed_by_user_id"] = data.get("actor_user_id")
    await mongo_db["commerce_returns"].update_one(
        {"_id": ObjectId(return_id)},
        {"$set": updates}
    )
    return {"success": True}
