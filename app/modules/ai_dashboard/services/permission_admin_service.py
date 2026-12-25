from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import bcrypt
from bson import ObjectId
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection, AsyncIOMotorDatabase

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.role_contract import APP_ROLES, build_role_contract_snapshot, normalize_app_role
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager
from app.modules.ai_dashboard.utils.bson import BsonConverter


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _email_ci_regex(email: str) -> dict[str, str]:
    return {"$regex": f"^{re.escape(email)}$", "$options": "i"}


def _id_query(value: str) -> dict[str, Any]:
    raw = str(value or "").strip()
    if not raw:
        raise HTTPException(status_code=422, detail="id is required")
    clauses: list[dict[str, Any]] = [{"_id": raw}]
    if ObjectId.is_valid(raw):
        clauses.append({"_id": ObjectId(raw)})
    return {"$or": clauses} if len(clauses) > 1 else clauses[0]


class PermissionAdminService:
    USER_STATUSES = {"active", "invited", "disabled"}
    MANAGED_APP_ROLES = ("business_admin", "business_manager", "operator", "viewer")

    def __init__(self):
        self._client: AsyncIOMotorClient = connection_manager.get_client(settings.MONGODB_URI)
        self._master_db: AsyncIOMotorDatabase = self._client[settings.MONGODB_DB]
        self._onboarded_businesses: AsyncIOMotorCollection = self._master_db["onboarded_businesses"]

    def _tenant_db(self, tenant_id: str) -> AsyncIOMotorDatabase:
        return self._client[tenant_id]

    @staticmethod
    def role_contract() -> dict[str, Any]:
        contract = build_role_contract_snapshot()
        contract["managed_app_roles"] = list(PermissionAdminService.MANAGED_APP_ROLES)
        contract["assignable_statuses"] = sorted(PermissionAdminService.USER_STATUSES)
        contract["all_app_roles"] = list(APP_ROLES)
        return contract

    async def tenant_exists(self, tenant_id: str) -> bool:
        row = await self._onboarded_businesses.find_one({"tenant_id": tenant_id}, {"_id": 1})
        return bool(row)

    @staticmethod
    def _sanitize_user(row: dict[str, Any]) -> dict[str, Any]:
        payload = {
            key: value
            for key, value in row.items()
            if key
            not in {
                "hashed_password",
                "password",
            }
        }
        return BsonConverter.convert(payload)

    async def list_users(
        self,
        *,
        tenant_id: str,
        q: str | None = None,
        role: str | None = None,
        status: str | None = None,
        limit: int = 100,
        skip: int = 0,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        query: dict[str, Any] = {}

        if q:
            query["$or"] = [
                {"name": {"$regex": q, "$options": "i"}},
                {"email": {"$regex": q, "$options": "i"}},
                {"role": {"$regex": q, "$options": "i"}},
            ]
        if role:
            query["role"] = normalize_app_role(role, tenant_id)
        if status:
            query["status"] = str(status).strip().lower()

        rows = (
            await db["users"]
            .find(query)
            .sort([("created_at", -1), ("createdAt", -1), ("_id", -1)])
            .skip(skip)
            .limit(limit)
            .to_list(length=limit)
        )
        total = await db["users"].count_documents(query)
        items = [self._sanitize_user(row) for row in rows]
        return {
            "tenant_id": tenant_id,
            "items": items,
            "count": len(items),
            "total": int(total),
            "limit": limit,
            "skip": skip,
        }

    def _normalize_user_role(self, *, tenant_id: str, role: str | None) -> str:
        normalized = normalize_app_role(role, tenant_id)
        if normalized not in self.MANAGED_APP_ROLES:
            raise HTTPException(
                status_code=422,
                detail=f"role must be one of {list(self.MANAGED_APP_ROLES)}",
            )
        return normalized

    def _normalize_user_status(self, status: str | None, default: str) -> str:
        value = str(status or default).strip().lower()
        if value not in self.USER_STATUSES:
            raise HTTPException(
                status_code=422,
                detail=f"status must be one of {sorted(self.USER_STATUSES)}",
            )
        return value

    async def create_user(
        self,
        *,
        tenant_id: str,
        payload: dict[str, Any],
        created_by: str,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        email = str(payload.get("email") or "").strip().lower()
        name = str(payload.get("name") or "").strip()
        if not email or not name:
            raise HTTPException(status_code=422, detail="name and email are required")

        existing = await db["users"].find_one({"email": _email_ci_regex(email)}, {"_id": 1})
        if existing:
            raise HTTPException(status_code=409, detail=f"User with email '{email}' already exists")

        role = self._normalize_user_role(tenant_id=tenant_id, role=str(payload.get("role") or "viewer"))
        status = self._normalize_user_status(str(payload.get("status") or "invited"), "invited")
        password = str(payload.get("password") or "").strip() or "kalptree-default-2026"
        hashed_password = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

        now = _now()
        user_doc = {
            "name": name,
            "email": email,
            "role": role,
            "status": status,
            "hashed_password": hashed_password,
            "created_at": now,
            "created_by": created_by,
            "updated_at": now,
            "updated_by": created_by,
        }
        result = await db["users"].insert_one(user_doc)
        row = await db["users"].find_one({"_id": result.inserted_id})
        return self._sanitize_user(row or user_doc)

    async def update_user(
        self,
        *,
        tenant_id: str,
        user_id: str,
        payload: dict[str, Any],
        updated_by: str,
        actor_username: str,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        existing = await db["users"].find_one(_id_query(user_id))
        if not existing:
            raise HTTPException(status_code=404, detail="User not found")

        update: dict[str, Any] = {
            "updated_at": _now(),
            "updated_by": updated_by,
        }

        if "name" in payload:
            name = str(payload.get("name") or "").strip()
            if name:
                update["name"] = name
        if "email" in payload:
            email = str(payload.get("email") or "").strip().lower()
            if not email:
                raise HTTPException(status_code=422, detail="email cannot be empty")
            duplicate = await db["users"].find_one(
                {
                    "email": _email_ci_regex(email),
                    "$nor": [_id_query(user_id)],
                },
                {"_id": 1},
            )
            if duplicate:
                raise HTTPException(status_code=409, detail=f"User with email '{email}' already exists")
            update["email"] = email

        if "role" in payload:
            next_role = self._normalize_user_role(tenant_id=tenant_id, role=str(payload.get("role") or ""))
            update["role"] = next_role
        if "status" in payload:
            update["status"] = self._normalize_user_status(str(payload.get("status") or ""), "active")

        if "password" in payload:
            password = str(payload.get("password") or "").strip()
            if password:
                update["hashed_password"] = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

        effective_email = str(update.get("email") or existing.get("email") or "").strip().lower()
        if effective_email and effective_email == str(actor_username or "").strip().lower():
            if str(update.get("status") or existing.get("status") or "active") == "disabled":
                raise HTTPException(status_code=400, detail="You cannot disable your own account")

        if len(update) <= 2:
            raise HTTPException(status_code=422, detail="No updatable fields provided")

        await db["users"].update_one(_id_query(user_id), {"$set": update})
        row = await db["users"].find_one(_id_query(user_id))
        return self._sanitize_user(row or {})

    async def delete_user(
        self,
        *,
        tenant_id: str,
        user_id: str,
        actor_username: str,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        existing = await db["users"].find_one(_id_query(user_id))
        if not existing:
            raise HTTPException(status_code=404, detail="User not found")

        email = str(existing.get("email") or "").strip().lower()
        if email and email == str(actor_username or "").strip().lower():
            raise HTTPException(status_code=400, detail="You cannot delete your own account")

        result = await db["users"].delete_one(_id_query(user_id))
        return {
            "deleted": bool(result.deleted_count),
            "tenant_id": tenant_id,
            "user_id": user_id,
            "count": int(result.deleted_count or 0),
        }


_permission_admin_service: PermissionAdminService | None = None


def get_permission_admin_service() -> PermissionAdminService:
    global _permission_admin_service
    if _permission_admin_service is None:
        _permission_admin_service = PermissionAdminService()
    return _permission_admin_service
