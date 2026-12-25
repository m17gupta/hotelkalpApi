from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo import ASCENDING, DESCENDING

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


BUILTIN_LOCALE_CODES = {"en", "hi", "hr", "zh-hant"}


class LanguageService:
    def __init__(self):
        client = connection_manager.get_client(settings.MONGODB_URI)
        master_db = client[settings.MONGODB_DB]
        self._languages: AsyncIOMotorCollection = master_db["system_languages"]

    async def ensure_indexes(self) -> None:
        await self._languages.create_index([("code", ASCENDING)], unique=True)
        await self._languages.create_index([("status", ASCENDING), ("updated_at", DESCENDING)])
        await self._languages.create_index([("is_default", ASCENDING), ("status", ASCENDING)])

    async def seed_defaults(self) -> None:
        now = _utc_now()
        defaults = [
            {
                "code": "en",
                "label": "English",
                "native_label": "English",
                "status": "active",
                "bundled": True,
                "is_default": True,
            },
            {
                "code": "hi",
                "label": "Hindi",
                "native_label": "हिंदी",
                "status": "active",
                "bundled": True,
                "is_default": False,
            },
            {
                "code": "hr",
                "label": "Croatian",
                "native_label": "Hrvatski",
                "status": "active",
                "bundled": True,
                "is_default": False,
            },
            {
                "code": "zh-hant",
                "label": "Traditional Chinese",
                "native_label": "繁體中文",
                "status": "active",
                "bundled": True,
                "is_default": False,
            },
        ]
        for row in defaults:
            await self._languages.update_one(
                {"code": row["code"]},
                {
                    "$setOnInsert": {
                        **row,
                        "created_at": now,
                        "updated_at": now,
                    }
                },
                upsert=True,
            )
        await self._languages.update_many(
            {"code": {"$nin": list(BUILTIN_LOCALE_CODES)}},
            {"$set": {"bundled": False, "updated_at": now}},
        )

        active_default = await self._languages.find_one(
            {"status": "active", "is_default": True},
            {"_id": 0, "code": 1},
        )
        if not active_default:
            await self._languages.update_one(
                {"code": "en"},
                {"$set": {"is_default": True, "status": "active", "updated_at": now}},
                upsert=True,
            )

    async def _ensure_single_default(self, code: str, now: datetime, updated_by: str) -> None:
        await self._languages.update_many(
            {"code": {"$ne": code}, "is_default": True},
            {"$set": {"is_default": False, "updated_by": updated_by, "updated_at": now}},
        )

    async def list_languages(self, *, include_inactive: bool = True) -> list[dict[str, Any]]:
        query: dict[str, Any] = {}
        if not include_inactive:
            query["status"] = "active"
        rows = await self._languages.find(query, {"_id": 0}).sort("code", ASCENDING).to_list(length=500)
        return rows

    async def get_default_language(self) -> dict[str, Any] | None:
        row = await self._languages.find_one({"is_default": True, "status": "active"}, {"_id": 0})
        if row:
            return row
        return await self._languages.find_one({"code": "en"}, {"_id": 0})

    async def upsert_language(
        self,
        *,
        code: str,
        label: str,
        native_label: str | None,
        status: str,
        bundled: bool,
        is_default: bool,
        updated_by: str,
    ) -> dict[str, Any]:
        now = _utc_now()
        clean_code = code.strip().lower()
        clean_status = status.strip().lower()
        if clean_status not in {"active", "inactive"}:
            raise ValueError("status must be 'active' or 'inactive'")
        if clean_code == "en" and clean_status != "active":
            raise ValueError("English (en) cannot be disabled")
        if is_default and clean_status != "active":
            raise ValueError("Default language must be active")

        payload = {
            "code": clean_code,
            "label": label.strip(),
            "native_label": (native_label or "").strip() or None,
            "status": clean_status,
            "bundled": bool(bundled or clean_code in BUILTIN_LOCALE_CODES),
            "is_default": bool(is_default),
            "updated_by": updated_by,
            "updated_at": now,
        }
        if payload["is_default"]:
            await self._ensure_single_default(clean_code, now, updated_by)

        await self._languages.update_one(
            {"code": clean_code},
            {
                "$set": payload,
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
        row = await self._languages.find_one({"code": clean_code}, {"_id": 0})
        return row or payload

    async def set_status(self, *, code: str, status: str, updated_by: str) -> dict[str, Any] | None:
        now = _utc_now()
        clean_code = code.strip().lower()
        clean_status = status.strip().lower()
        if clean_status not in {"active", "inactive"}:
            raise ValueError("status must be 'active' or 'inactive'")

        existing = await self._languages.find_one({"code": clean_code}, {"_id": 0})
        if not existing:
            return None

        if clean_code == "en" and clean_status != "active":
            raise ValueError("English (en) cannot be disabled")
        if clean_status == "inactive" and bool(existing.get("is_default")):
            raise ValueError("Default language cannot be deactivated. Set another default first.")

        await self._languages.update_one(
            {"code": clean_code},
            {
                "$set": {
                    "status": clean_status,
                    "updated_by": updated_by,
                    "updated_at": now,
                }
            },
        )
        row = await self._languages.find_one({"code": clean_code}, {"_id": 0})
        return row

    async def set_default(self, *, code: str, updated_by: str) -> dict[str, Any] | None:
        now = _utc_now()
        clean_code = code.strip().lower()
        existing = await self._languages.find_one({"code": clean_code}, {"_id": 0})
        if not existing:
            return None
        if str(existing.get("status") or "").strip().lower() != "active":
            raise ValueError("Cannot set default on an inactive language")
        await self._ensure_single_default(clean_code, now, updated_by)
        await self._languages.update_one(
            {"code": clean_code},
            {
                "$set": {
                    "is_default": True,
                    "updated_by": updated_by,
                    "updated_at": now,
                }
            },
        )
        row = await self._languages.find_one({"code": clean_code}, {"_id": 0})
        return row


_language_service: LanguageService | None = None


def get_language_service() -> LanguageService:
    global _language_service
    if _language_service is None:
        _language_service = LanguageService()
    return _language_service
