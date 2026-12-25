from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager


def _now() -> datetime:
    return datetime.now(timezone.utc)


class UsageService:
    METRIC_WORKFLOW_RUNS = "workflow_runs"
    METRIC_WEBSITE_GENERATIONS = "website_generations"
    METRIC_TRAINING_FILES = "training_files"

    def __init__(self):
        client = connection_manager.get_client(settings.MONGODB_URI)
        master_db = client[settings.MONGODB_DB]
        self._limits: AsyncIOMotorCollection = master_db["tenant_usage_limits"]
        self._usage: AsyncIOMotorCollection = master_db["tenant_usage_counters"]

    @staticmethod
    def default_limits() -> dict[str, int]:
        return {
            UsageService.METRIC_WORKFLOW_RUNS: max(0, int(settings.TENANT_DEFAULT_MONTHLY_WORKFLOW_RUN_LIMIT)),
            UsageService.METRIC_WEBSITE_GENERATIONS: max(0, int(settings.TENANT_DEFAULT_MONTHLY_WEBSITE_LIMIT)),
            UsageService.METRIC_TRAINING_FILES: max(0, int(settings.TENANT_DEFAULT_MONTHLY_TRAINING_FILE_LIMIT)),
        }

    @staticmethod
    def current_period(value: datetime | None = None) -> str:
        stamp = value or _now()
        return stamp.strftime("%Y-%m")

    async def ensure_indexes(self) -> None:
        await self._limits.create_index([("tenant_id", 1)], unique=True)
        await self._usage.create_index([("tenant_id", 1), ("period", 1)], unique=True)

    async def get_limits(self, tenant_id: str) -> dict[str, int]:
        defaults = self.default_limits()
        doc = await self._limits.find_one({"tenant_id": tenant_id})
        if not doc:
            return defaults
        overrides = doc.get("limits") or {}
        for key in defaults:
            raw = overrides.get(key)
            if raw is None:
                continue
            try:
                defaults[key] = max(0, int(raw))
            except Exception:
                continue
        return defaults

    async def set_limits(
        self,
        *,
        tenant_id: str,
        limits: dict[str, int],
        updated_by: str,
    ) -> dict[str, int]:
        normalized = self.default_limits()
        for key, value in limits.items():
            if key not in normalized:
                continue
            normalized[key] = max(0, int(value))

        now = _now()
        await self._limits.update_one(
            {"tenant_id": tenant_id},
            {
                "$set": {
                    "limits": normalized,
                    "updated_at": now,
                    "updated_by": updated_by,
                },
                "$setOnInsert": {
                    "created_at": now,
                },
            },
            upsert=True,
        )
        return normalized

    async def get_usage(self, tenant_id: str, period: str | None = None) -> dict[str, Any]:
        use_period = period or self.current_period()
        doc = await self._usage.find_one({"tenant_id": tenant_id, "period": use_period})
        counters = doc.get("counters") if doc else {}
        if not isinstance(counters, dict):
            counters = {}
        return {
            "tenant_id": tenant_id,
            "period": use_period,
            "counters": {
                self.METRIC_WORKFLOW_RUNS: int(counters.get(self.METRIC_WORKFLOW_RUNS, 0) or 0),
                self.METRIC_WEBSITE_GENERATIONS: int(counters.get(self.METRIC_WEBSITE_GENERATIONS, 0) or 0),
                self.METRIC_TRAINING_FILES: int(counters.get(self.METRIC_TRAINING_FILES, 0) or 0),
            },
        }

    async def ensure_capacity(self, *, tenant_id: str, metric: str, units: int = 1) -> None:
        if units <= 0:
            return
        limits = await self.get_limits(tenant_id)
        limit = int(limits.get(metric, 0) or 0)
        if limit <= 0:
            return
        usage = await self.get_usage(tenant_id)
        used = int((usage.get("counters") or {}).get(metric, 0) or 0)
        next_value = used + units
        if next_value > limit:
            raise HTTPException(
                status_code=429,
                detail={
                    "message": f"Usage limit reached for metric '{metric}'",
                    "metric": metric,
                    "period": usage.get("period"),
                    "used": used,
                    "limit": limit,
                    "requested_units": units,
                },
            )

    async def record_usage(
        self,
        *,
        tenant_id: str,
        metric: str,
        units: int = 1,
        period: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if units == 0:
            return await self.get_summary(tenant_id=tenant_id, period=period)

        use_period = period or self.current_period()
        now = _now()
        await self._usage.update_one(
            {"tenant_id": tenant_id, "period": use_period},
            {
                "$setOnInsert": {
                    "tenant_id": tenant_id,
                    "period": use_period,
                    "created_at": now,
                },
                "$inc": {f"counters.{metric}": int(units)},
                "$set": {
                    "updated_at": now,
                    "last_event_at": now,
                    "last_event_metric": metric,
                    "last_event_metadata": metadata or {},
                },
            },
            upsert=True,
        )
        return await self.get_summary(tenant_id=tenant_id, period=use_period)

    async def get_summary(self, *, tenant_id: str, period: str | None = None) -> dict[str, Any]:
        limits = await self.get_limits(tenant_id)
        usage = await self.get_usage(tenant_id, period=period)
        counters = usage.get("counters") or {}
        summary: dict[str, Any] = {
            "tenant_id": tenant_id,
            "period": usage.get("period"),
            "limits": limits,
            "usage": counters,
            "metrics": {},
        }

        for metric, limit in limits.items():
            used = int(counters.get(metric, 0) or 0)
            remaining = None if limit <= 0 else max(0, limit - used)
            percent = 0 if limit <= 0 else min(100, round((used / limit) * 100, 2))
            summary["metrics"][metric] = {
                "used": used,
                "limit": limit,
                "remaining": remaining,
                "percent_used": percent,
                "is_unlimited": limit <= 0,
            }

        return summary


_usage_service: UsageService | None = None


def get_usage_service() -> UsageService:
    global _usage_service
    if _usage_service is None:
        _usage_service = UsageService()
    return _usage_service
