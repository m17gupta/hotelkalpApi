from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager

DEFAULT_DB_SOURCE_ID = "default_env"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _mask_uri(uri: str) -> str:
    text = str(uri or "").strip()
    if not text:
        return ""
    text = re.sub(r"//([^:/@]+):([^@]+)@", r"//\1:***@", text)
    if "?" in text:
        text = text.split("?", 1)[0]
    return text


def _normalize_source_id(value: str) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    slug = re.sub(r"[^a-z0-9_-]+", "_", raw)
    slug = re.sub(r"_+", "_", slug).strip("_")
    return slug


def _validate_mongo_uri(uri: str) -> str:
    value = str(uri or "").strip()
    if not value:
        raise ValueError("mongo_uri is required")
    if not (value.startswith("mongodb://") or value.startswith("mongodb+srv://")):
        raise ValueError("mongo_uri must start with mongodb:// or mongodb+srv://")
    return value


class DbSourceService:
    def __init__(self) -> None:
        self._master_client: AsyncIOMotorClient = connection_manager.get_client(settings.MONGODB_URI)
        self._master_db = self._master_client[settings.MONGODB_DB]
        self._sources: AsyncIOMotorCollection = self._master_db["db_sources"]

    @staticmethod
    def _default_source() -> dict[str, Any]:
        return {
            "source_id": DEFAULT_DB_SOURCE_ID,
            "label": "Default (.env)",
            "uri_hint": _mask_uri(settings.MONGODB_URI),
            "is_default": True,
            "is_active": True,
            "created_at": None,
            "updated_at": None,
            "updated_by": "system",
        }

    @staticmethod
    def _to_public(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "source_id": str(row.get("source_id") or "").strip(),
            "label": str(row.get("label") or "").strip(),
            "uri_hint": _mask_uri(str(row.get("mongo_uri") or "")),
            "is_default": False,
            "is_active": bool(row.get("is_active", True)),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "updated_by": row.get("updated_by"),
        }

    async def list_sources(self) -> list[dict[str, Any]]:
        rows = await self._sources.find({"is_deleted": {"$ne": True}}).sort("updated_at", -1).to_list(length=200)
        items = [self._default_source()]
        for row in rows:
            source_id = _normalize_source_id(str(row.get("source_id") or ""))
            if not source_id:
                continue
            if source_id == DEFAULT_DB_SOURCE_ID:
                continue
            row["source_id"] = source_id
            items.append(self._to_public(row))
        return items

    async def create_or_update_source(
        self,
        *,
        source_id: str | None,
        label: str,
        mongo_uri: str,
        updated_by: str,
        is_active: bool = True,
    ) -> dict[str, Any]:
        clean_label = str(label or "").strip()
        if not clean_label:
            raise ValueError("label is required")

        clean_uri = _validate_mongo_uri(mongo_uri)
        candidate_id = _normalize_source_id(source_id or clean_label)
        if not candidate_id:
            raise ValueError("source_id is invalid")
        if candidate_id == DEFAULT_DB_SOURCE_ID:
            raise ValueError(f"source_id '{DEFAULT_DB_SOURCE_ID}' is reserved")

        test_client = connection_manager.get_client(clean_uri)
        await test_client.admin.command("ping")

        now = _now()
        payload = {
            "source_id": candidate_id,
            "label": clean_label,
            "mongo_uri": clean_uri,
            "is_active": bool(is_active),
            "updated_at": now,
            "updated_by": str(updated_by or "system"),
            "is_deleted": False,
        }
        await self._sources.update_one(
            {"source_id": candidate_id},
            {
                "$set": payload,
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
        row = await self._sources.find_one({"source_id": candidate_id})
        if not row:
            raise ValueError("Failed to store db source")
        return self._to_public(row)

    async def delete_source(self, source_id: str) -> bool:
        clean_id = _normalize_source_id(source_id)
        if not clean_id:
            raise ValueError("source_id is required")
        if clean_id == DEFAULT_DB_SOURCE_ID:
            raise ValueError(f"'{DEFAULT_DB_SOURCE_ID}' cannot be deleted")
        result = await self._sources.update_one(
            {"source_id": clean_id},
            {"$set": {"is_deleted": True, "updated_at": _now()}},
        )
        return result.modified_count > 0

    async def resolve_uri(self, source_id: str | None) -> str:
        clean_id = _normalize_source_id(source_id or "")
        if not clean_id or clean_id == DEFAULT_DB_SOURCE_ID:
            return settings.MONGODB_URI
        row = await self._sources.find_one(
            {
                "source_id": clean_id,
                "is_deleted": {"$ne": True},
                "is_active": {"$ne": False},
            }
        )
        if not row:
            raise ValueError("Selected db source does not exist or is inactive")
        uri = str(row.get("mongo_uri") or "").strip()
        return _validate_mongo_uri(uri)


_db_source_service_singleton: DbSourceService | None = None


def get_db_source_service() -> DbSourceService:
    global _db_source_service_singleton
    if _db_source_service_singleton is None:
        _db_source_service_singleton = DbSourceService()
    return _db_source_service_singleton

