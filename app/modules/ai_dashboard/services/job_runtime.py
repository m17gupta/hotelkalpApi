from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional
from uuid import uuid4

from fastapi import Request
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import PyMongoError

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.database import db
from app.modules.ai_dashboard.schemas.jobs import JobRecord

logger = logging.getLogger(__name__)


class JobRuntime:
    def __init__(self, job_collection: AsyncIOMotorCollection | None = None):
        self._jobs: Dict[str, JobRecord] = {}
        self._subscribers: Dict[str, set[asyncio.Queue]] = defaultdict(set)
        self._lock = asyncio.Lock()
        self._job_collection = job_collection

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _from_doc(doc: dict[str, Any]) -> JobRecord:
        payload = {k: v for k, v in doc.items() if k != "_id"}
        return JobRecord.model_validate(payload)

    async def load_recent(self, limit: int = 500) -> None:
        if self._job_collection is None:
            return
        try:
            docs = (
                await self._job_collection.find({})
                .sort("created_at", -1)
                .limit(max(1, min(limit, 5000)))
                .to_list(length=max(1, min(limit, 5000)))
            )
        except Exception as exc:
            logger.warning("Failed to preload job cache: %s", exc)
            return

        async with self._lock:
            for doc in docs:
                try:
                    row = self._from_doc(doc)
                except Exception:
                    continue
                self._jobs[row.job_id] = row

    async def _persist(self, record: JobRecord) -> None:
        if self._job_collection is None:
            return
        try:
            await self._job_collection.replace_one(
                {"job_id": record.job_id},
                record.model_dump(mode="python"),
                upsert=True,
            )
        except PyMongoError as exc:
            logger.warning("Failed to persist job=%s: %s", record.job_id, exc)

    async def create_job(
        self,
        *,
        kind: str,
        requested_by: str,
        tenant_id: str | None = None,
        payload: Optional[dict[str, Any]] = None,
    ) -> JobRecord:
        job_id = str(uuid4())
        record = JobRecord(
            job_id=job_id,
            kind=kind,
            status="queued",
            tenant_id=tenant_id,
            requested_by=requested_by,
            created_at=self._now(),
            payload=payload or {},
        )
        async with self._lock:
            self._jobs[job_id] = record
        await self._persist(record)
        await self._publish(job_id)
        return record

    async def list_jobs(self, tenant_id: str | None = None, limit: int = 100) -> list[JobRecord]:
        max_limit = max(1, min(limit, 500))
        if self._job_collection is not None:
            query: dict[str, Any] = {}
            if tenant_id:
                query["tenant_id"] = tenant_id
            try:
                docs = (
                    await self._job_collection.find(query)
                    .sort("created_at", -1)
                    .limit(max_limit)
                    .to_list(length=max_limit)
                )
                rows = []
                for doc in docs:
                    try:
                        row = self._from_doc(doc)
                        rows.append(row)
                    except Exception:
                        continue
                async with self._lock:
                    for row in rows:
                        self._jobs[row.job_id] = row
                return rows
            except PyMongoError as exc:
                logger.warning("Failed to list jobs from store: %s", exc)

        async with self._lock:
            rows = list(self._jobs.values())
            if tenant_id:
                rows = [row for row in rows if row.tenant_id == tenant_id]
            rows.sort(key=lambda row: row.created_at, reverse=True)
            return rows[:max_limit]

    async def get_job(self, job_id: str) -> JobRecord | None:
        async with self._lock:
            row = self._jobs.get(job_id)
        if row is not None:
            return row

        if self._job_collection is None:
            return None
        try:
            doc = await self._job_collection.find_one({"job_id": job_id})
        except PyMongoError as exc:
            logger.warning("Failed to fetch job=%s from store: %s", job_id, exc)
            return None
        if not doc:
            return None
        try:
            row = self._from_doc(doc)
        except Exception:
            return None
        async with self._lock:
            self._jobs[job_id] = row
        return row

    async def set_progress(
        self,
        job_id: str,
        *,
        progress: int | None = None,
        current_step: str | None = None,
        message: str | None = None,
    ) -> None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            if progress is not None:
                job.progress = max(0, min(100, int(progress)))
            if current_step is not None:
                job.current_step = current_step
            if message is not None:
                job.message = message
            snapshot = job.model_copy(deep=True)
        await self._persist(snapshot)
        await self._publish(job_id)

    async def append_log(self, job_id: str, line: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        async with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.logs.append(f"[{stamp}] {line}")
            snapshot = job.model_copy(deep=True)
        await self._persist(snapshot)
        await self._publish(job_id)

    async def complete(self, job_id: str, result: dict[str, Any]) -> None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.status = "completed"
            job.progress = 100
            job.finished_at = self._now()
            job.result = result
            job.error = None
            if not job.message:
                job.message = "Job completed."
            snapshot = job.model_copy(deep=True)
        await self._persist(snapshot)
        await self._publish(job_id)

    async def fail(self, job_id: str, error: str) -> None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.status = "failed"
            job.finished_at = self._now()
            job.error = error
            job.message = "Job failed."
            snapshot = job.model_copy(deep=True)
        await self._persist(snapshot)
        await self._publish(job_id)

    async def run_job(
        self,
        job_id: str,
        worker: Callable[[str], Awaitable[dict[str, Any]]],
    ) -> None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.status = "running"
            job.started_at = self._now()
            job.message = "Job started."
            snapshot = job.model_copy(deep=True)
        await self._persist(snapshot)
        await self._publish(job_id)

        try:
            result = await worker(job_id)
            await self.complete(job_id, result)
        except Exception as exc:
            await self.fail(job_id, str(exc))

    async def subscribe(self, job_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=25)
        async with self._lock:
            self._subscribers[job_id].add(queue)
            row = self._jobs.get(job_id)
        if row:
            await queue.put(row.model_dump(mode="json"))
        return queue

    async def unsubscribe(self, job_id: str, queue: asyncio.Queue) -> None:
        async with self._lock:
            subscribers = self._subscribers.get(job_id)
            if not subscribers:
                return
            subscribers.discard(queue)
            if not subscribers:
                self._subscribers.pop(job_id, None)

    async def _publish(self, job_id: str) -> None:
        async with self._lock:
            row = self._jobs.get(job_id)
            subscribers = list(self._subscribers.get(job_id, set()))
        if not row:
            return
        payload = row.model_dump(mode="json")
        for queue in subscribers:
            if queue.full():
                continue
            await queue.put(payload)

    async def stream(self, job_id: str):
        queue = await self.subscribe(job_id)
        try:
            while True:
                event = await queue.get()
                yield f"event: job\ndata: {json.dumps(event, ensure_ascii=True)}\n\n"
                status = str(event.get("status") or "")
                if status in {"completed", "failed", "cancelled"}:
                    break
        finally:
            await self.unsubscribe(job_id, queue)

    async def stats(self) -> dict[str, int]:
        async with self._lock:
            rows = list(self._jobs.values())
        return {
            "total": len(rows),
            "queued": len([job for job in rows if job.status == "queued"]),
            "running": len([job for job in rows if job.status == "running"]),
            "completed": len([job for job in rows if job.status == "completed"]),
            "failed": len([job for job in rows if job.status == "failed"]),
        }


def get_job_runtime(request: Request) -> JobRuntime:
    runtime = getattr(request.app.state, "job_runtime", None)
    if runtime is None:
        try:
            collection = db.get_client()[settings.MONGODB_DB][settings.JOB_STORE_COLLECTION]
        except Exception:
            collection = None
        runtime = JobRuntime(job_collection=collection)
        request.app.state.job_runtime = runtime
    return runtime
