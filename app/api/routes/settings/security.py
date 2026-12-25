from datetime import UTC, datetime
from typing import Any
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Body
from pymongo import ReturnDocument

from app.core.config import get_settings
from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.mongo import get_runtime_motor_database

router = APIRouter(tags=["settings - Security Policy"])

DEFAULT_SECURITY_POLICY: dict[str, Any] = {
    "twoFactor": {
        "enforcement": "optional",
        "allowedMethods": ["totp", "email"],
        "gracePeriodDays": 14,
    },
    "passkeys": {
        "enabled": True,
        "allowBiometric": True,
        "requireUserVerification": True,
    },
    "sessions": {
        "idleTimeoutMinutes": 60,
        "maxConcurrentSessions": 3,
        "forceReauthOnSensitive": True,
        "ipAllowlist": [],
    },
}


def _to_object_id(val: Any) -> ObjectId | None:
    if isinstance(val, ObjectId):
        return val
    if isinstance(val, str) and ObjectId.is_valid(val):
        return ObjectId(val)
    return None


@router.get("/security")
async def get_security_policy(
    session: SessionContext = Depends(require_permission("publishing.pages.read")),
) -> dict[str, Any]:
    if not session.tenant_db_name:
        raise HTTPException(
            status_code=409,
            detail="Select a business workspace before accessing security settings.",
        )
    database = get_runtime_motor_database(
        get_settings(),
        database_name=session.tenant_db_name,
    )
    doc = await database["business_security_policy"].find_one({"key": "default_security_policy"})
    if not doc:
        return {"success": True, "data": DEFAULT_SECURITY_POLICY}
    
    result = dict(doc)
    result.pop("_id", None)
    result.pop("key", None)
    return {"success": True, "data": result}


@router.put("/security")
async def update_security_policy(
    payload: dict[str, Any] = Body(...),
    session: SessionContext = Depends(require_permission("publishing.blueprints.manage")),
) -> dict[str, Any]:
    if not session.tenant_db_name:
        raise HTTPException(
            status_code=409,
            detail="Select a business workspace before updating security settings.",
        )
    database = get_runtime_motor_database(
        get_settings(),
        database_name=session.tenant_db_name,
    )
    now = datetime.now(UTC)
    doc = dict(payload)
    doc.pop("_id", None)
    doc.pop("key", None)
    doc["updatedAt"] = now

    updated = await database["business_security_policy"].find_one_and_update(
        {"key": "default_security_policy"},
        {
            "$set": doc,
            "$setOnInsert": {"_id": ObjectId(), "createdAt": now},
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    result = dict(updated)
    result.pop("_id", None)
    result.pop("key", None)
    return {"success": True, "data": result, "message": "Security policy updated successfully."}
