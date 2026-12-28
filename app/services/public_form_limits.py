"""Fixed-window limits for business-owned guest forms."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from fastapi import HTTPException
from pymongo import ReturnDocument
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database


async def rate_limit(name, identity, address, *, collection="event_response_limits"):
    # Reuse a bounded number of counters, keeping guest identity out of the collection.
    now = datetime.now(UTC)
    minute = int(now.timestamp()) // 60
    bucket = sha256(f"{identity}:{address}:{minute % 1440}".encode()).hexdigest()
    counters = get_runtime_motor_database(get_settings(), database_name=name)[collection]
    await counters.update_one({"_id": bucket}, {"$setOnInsert": {"minute": minute, "count": 0}}, upsert=True)
    await counters.update_one({"_id": bucket, "minute": {"$ne": minute}}, {"$set": {"minute": minute, "count": 0}})
    row = await counters.find_one_and_update(
        {"_id": bucket}, {"$inc": {"count": 1}, "$set": {"expiresAt": now + timedelta(days=2)}},
        return_document=ReturnDocument.AFTER,
    )
    if row["count"] > 20:
        label = "enquiry" if collection == "hotel_enquiry_limits" else "response"
        raise HTTPException(429, f"Please wait a minute before sending another {label}.")
