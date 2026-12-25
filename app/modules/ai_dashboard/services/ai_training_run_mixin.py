from __future__ import annotations

import asyncio
from typing import Any

from app.modules.ai_dashboard.services.helpers.ai_training_utils import _compact_text, _now, _sanitize_error_text


class AITrainingRunMixin:
    async def _mark_run_running(self, *, tenant_id: str, run_id: str, initial_stage: str) -> None:
        now = _now()
        await self._runs.update_one(
            {"tenant_id": tenant_id, "run_id": run_id, "status": {"$nin": list(self.TERMINAL_STATES)}},
            {
                "$set": {
                    "status": "running",
                    "stage": initial_stage,
                    "started_at": now,
                    "updated_at": now,
                    "message": "Run started.",
                },
                "$push": {"logs": f"[{now.strftime('%H:%M:%S')}] Run started"},
            },
        )

    async def _touch_source_status(
        self,
        *,
        tenant_id: str,
        source_id: str,
        status: str,
        run_id: str,
        requested_by: str,
        error: str | None = None,
        stats: dict[str, Any] | None = None,
    ) -> None:
        now = _now()
        update: dict[str, Any] = {
            "status": status,
            "updated_at": now,
            "updated_by": requested_by,
            "last_sync_run_id": run_id,
            "last_error": _sanitize_error_text(error) if error else None,
        }
        if status == "ready":
            update["last_sync_at"] = now
        if stats is not None:
            update["stats"] = stats
        await self._sources.update_one({"tenant_id": tenant_id, "source_id": source_id}, {"$set": update})

    async def _is_cancelled(self, *, tenant_id: str, run_id: str) -> bool:
        row = await self._runs.find_one({"tenant_id": tenant_id, "run_id": run_id}, {"status": 1})
        return str((row or {}).get("status") or "") == "cancelled"

    async def _raise_if_cancelled(self, *, tenant_id: str, run_id: str) -> None:
        if await self._is_cancelled(tenant_id=tenant_id, run_id=run_id):
            raise asyncio.CancelledError("Run cancelled")

    async def _update_progress(
        self,
        *,
        tenant_id: str,
        run_id: str,
        stage: str,
        progress_pct: int,
        message: str,
        counters: dict[str, int],
    ) -> None:
        now = _now()
        safe_message = _sanitize_error_text(message, max_len=320)
        log_line = f"[{now.strftime('%H:%M:%S')}] {progress_pct}% {stage} - {safe_message}"
        await self._runs.update_one(
            {"tenant_id": tenant_id, "run_id": run_id, "status": {"$nin": list(self.TERMINAL_STATES)}},
            {
                "$set": {
                    "stage": stage,
                    "progress_pct": progress_pct,
                    "message": safe_message,
                    "updated_at": now,
                    "counters": counters,
                },
                "$push": {"logs": log_line},
            },
        )

    async def _finish_run_success(
        self,
        *,
        tenant_id: str,
        run_id: str,
        message: str,
        counters: dict[str, int],
    ) -> None:
        now = _now()
        await self._runs.update_one(
            {"tenant_id": tenant_id, "run_id": run_id, "status": {"$nin": list(self.TERMINAL_STATES)}},
            {
                "$set": {
                    "status": "completed",
                    "stage": "ready",
                    "progress_pct": 100,
                    "message": message,
                    "ended_at": now,
                    "updated_at": now,
                    "counters": counters,
                },
                "$push": {"logs": f"[{now.strftime('%H:%M:%S')}] Run completed"},
            },
        )

    async def _finish_run_error(
        self,
        *,
        tenant_id: str,
        run_id: str,
        error: str,
    ) -> None:
        now = _now()
        safe_error = _sanitize_error_text(error)
        await self._runs.update_one(
            {"tenant_id": tenant_id, "run_id": run_id, "status": {"$nin": list(self.TERMINAL_STATES)}},
            {
                "$set": {
                    "status": "failed",
                    "stage": "error",
                    "message": "Run failed.",
                    "error": safe_error,
                    "ended_at": now,
                    "updated_at": now,
                },
                "$push": {"logs": f"[{now.strftime('%H:%M:%S')}] ERROR: {_compact_text(safe_error)}"},
            },
        )
