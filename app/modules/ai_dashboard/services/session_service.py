from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo import ReturnDocument

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.role_contract import role_profile_from_app
from app.modules.ai_dashboard.core.security import create_access_token
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SessionService:
    def __init__(self):
        client = connection_manager.get_client(settings.MONGODB_URI)
        master_db = client[settings.MONGODB_DB]
        self._sessions: AsyncIOMotorCollection = master_db["auth_sessions"]

    async def ensure_indexes(self) -> None:
        await self._sessions.create_index([("session_id", 1)], unique=True)
        await self._sessions.create_index([("username", 1), ("created_at", -1)])
        await self._sessions.create_index([("expires_at", 1)], expireAfterSeconds=0)

    async def issue_tokens(
        self,
        *,
        base_claims: dict[str, Any],
        username: str,
        role: str,
        tenant_id: str | None,
        db_name: str,
        company_name: str | None,
        display_name: str | None,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        session_id = str(uuid4())
        role_profile = str(base_claims.get("role_profile") or role_profile_from_app(role, tenant_id))
        refresh_token = secrets.token_urlsafe(64)
        refresh_hash = _sha256(refresh_token)
        refresh_expires_at = now + timedelta(days=max(1, settings.REFRESH_TOKEN_EXPIRE_DAYS))

        await self._sessions.insert_one(
            {
                "session_id": session_id,
                "username": username,
                "role": role,
                "role_profile": role_profile,
                "tenant_id": tenant_id,
                "db_name": db_name,
                "company_name": company_name,
                "display_name": display_name,
                "refresh_token_hash": refresh_hash,
                "created_at": now,
                "updated_at": now,
                "last_seen_at": now,
                "expires_at": refresh_expires_at,
                "is_revoked": False,
                "user_agent": (user_agent or "")[:240],
                "ip_address": (ip_address or "")[:64],
            }
        )
        await self._trim_user_sessions(username=username, tenant_id=tenant_id)

        access_payload = {
            **base_claims,
            "sid": session_id,
        }
        access_token = create_access_token(data=access_payload)

        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "session_id": session_id,
            "token_type": "bearer",
            "dbName": db_name,
            "role": role,
            "roleProfile": role_profile,
            "tenantId": tenant_id,
            "companyName": company_name,
            "displayName": display_name,
            "access_expires_minutes": settings.ACCESS_TOKEN_EXPIRE_MINUTES,
            "refresh_expires_days": settings.REFRESH_TOKEN_EXPIRE_DAYS,
        }

    async def refresh_tokens(
        self,
        *,
        session_id: str,
        refresh_token: str,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> dict[str, Any]:
        if not session_id or not refresh_token:
            raise HTTPException(status_code=401, detail="Refresh token is required")

        now = _utc_now()
        refresh_hash = _sha256(refresh_token)
        new_refresh_token = secrets.token_urlsafe(64)
        new_refresh_hash = _sha256(new_refresh_token)
        refresh_expires_at = now + timedelta(days=max(1, settings.REFRESH_TOKEN_EXPIRE_DAYS))

        doc = await self._sessions.find_one_and_update(
            {
                "session_id": session_id,
                "refresh_token_hash": refresh_hash,
                "is_revoked": False,
                "expires_at": {"$gt": now},
            },
            {
                "$set": {
                    "refresh_token_hash": new_refresh_hash,
                    "updated_at": now,
                    "last_seen_at": now,
                    "expires_at": refresh_expires_at,
                    "user_agent": (user_agent or "")[:240],
                    "ip_address": (ip_address or "")[:64],
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if not doc:
            raise HTTPException(status_code=401, detail="Invalid or expired refresh session")

        username = str(doc.get("username") or "").strip()
        role = str(doc.get("role") or "").strip()
        tenant_id = str(doc.get("tenant_id") or "").strip() or None
        role_profile = str(doc.get("role_profile") or "").strip() or role_profile_from_app(role, tenant_id)
        db_name = str(doc.get("db_name") or "").strip() or tenant_id or settings.MONGODB_DB
        company_name = str(doc.get("company_name") or "").strip() or None
        display_name = str(doc.get("display_name") or "").strip() or None

        base_claims = {
            "sub": username,
            "username": username,
            "role": role,
            "role_profile": role_profile,
            "tenant_id": tenant_id,
            "db_name": db_name,
            "company_name": company_name,
        }
        access_token = create_access_token(data={**base_claims, "sid": session_id})

        return {
            "access_token": access_token,
            "refresh_token": new_refresh_token,
            "session_id": session_id,
            "token_type": "bearer",
            "dbName": db_name,
            "role": role,
            "roleProfile": role_profile,
            "tenantId": tenant_id,
            "companyName": company_name,
            "displayName": display_name,
            "access_expires_minutes": settings.ACCESS_TOKEN_EXPIRE_MINUTES,
            "refresh_expires_days": settings.REFRESH_TOKEN_EXPIRE_DAYS,
        }

    async def list_sessions(
        self,
        *,
        username: str,
        tenant_id: str | None = None,
        include_revoked: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"username": username}
        if tenant_id:
            query["tenant_id"] = tenant_id
        if not include_revoked:
            query["is_revoked"] = False

        rows = (
            await self._sessions.find(query)
            .sort("created_at", -1)
            .limit(max(1, min(limit, 200)))
            .to_list(length=max(1, min(limit, 200)))
        )
        return [self._public_session(row) for row in rows]

    async def revoke_session(
        self,
        *,
        session_id: str,
        username: str,
    ) -> bool:
        now = _utc_now()
        res = await self._sessions.update_one(
            {
                "session_id": session_id,
                "username": username,
                "is_revoked": False,
            },
            {"$set": {"is_revoked": True, "updated_at": now}},
        )
        return bool(res.modified_count)

    async def revoke_all_sessions(
        self,
        *,
        username: str,
        tenant_id: str | None = None,
        exclude_session_id: str | None = None,
    ) -> int:
        now = _utc_now()
        query: dict[str, Any] = {
            "username": username,
            "is_revoked": False,
        }
        if tenant_id:
            query["tenant_id"] = tenant_id
        if exclude_session_id:
            query["session_id"] = {"$ne": exclude_session_id}

        res = await self._sessions.update_many(
            query,
            {"$set": {"is_revoked": True, "updated_at": now}},
        )
        return int(res.modified_count)

    async def validate_access_session(
        self,
        *,
        session_id: str | None,
        username: str,
    ) -> None:
        if not session_id:
            return
        now = _utc_now()
        doc = await self._sessions.find_one(
            {
                "session_id": session_id,
                "username": username,
                "is_revoked": False,
                "expires_at": {"$gt": now},
            },
            {"session_id": 1},
        )
        if not doc:
            raise HTTPException(status_code=401, detail="Session expired or revoked")
        await self._sessions.update_one(
            {"session_id": session_id},
            {"$set": {"last_seen_at": now, "updated_at": now}},
        )

    async def _trim_user_sessions(self, *, username: str, tenant_id: str | None) -> None:
        max_sessions = max(1, int(settings.SESSION_MAX_ACTIVE_PER_USER))
        query: dict[str, Any] = {
            "username": username,
            "is_revoked": False,
        }
        if tenant_id:
            query["tenant_id"] = tenant_id

        rows = await self._sessions.find(query).sort("created_at", -1).to_list(length=max_sessions + 50)
        if len(rows) <= max_sessions:
            return
        stale = rows[max_sessions:]
        stale_ids = [str(item.get("session_id") or "") for item in stale if item.get("session_id")]
        if not stale_ids:
            return
        await self._sessions.update_many(
            {"session_id": {"$in": stale_ids}},
            {"$set": {"is_revoked": True, "updated_at": _utc_now()}},
        )

    @staticmethod
    def _public_session(doc: dict[str, Any]) -> dict[str, Any]:
        return {
            "session_id": str(doc.get("session_id") or ""),
            "role": str(doc.get("role") or ""),
            "role_profile": str(doc.get("role_profile") or "") or None,
            "tenant_id": str(doc.get("tenant_id") or "") or None,
            "db_name": str(doc.get("db_name") or "") or None,
            "company_name": str(doc.get("company_name") or "") or None,
            "display_name": str(doc.get("display_name") or "") or None,
            "user_agent": str(doc.get("user_agent") or "") or None,
            "ip_address": str(doc.get("ip_address") or "") or None,
            "created_at": doc.get("created_at"),
            "last_seen_at": doc.get("last_seen_at"),
            "expires_at": doc.get("expires_at"),
            "is_revoked": bool(doc.get("is_revoked", False)),
        }


_session_service: SessionService | None = None


def get_session_service() -> SessionService:
    global _session_service
    if _session_service is None:
        _session_service = SessionService()
    return _session_service
