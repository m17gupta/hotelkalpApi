from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

from fastapi import Request

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.services.job_runtime import JobRuntime

logger = logging.getLogger(__name__)

JobHandler = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class JobQueue:
    def __init__(
        self,
        *,
        runtime: JobRuntime,
        redis_url: str | None = None,
        queue_key: str | None = None,
        concurrency: int | None = None,
    ):
        self._runtime = runtime
        self._queue_key = queue_key or settings.REDIS_JOB_QUEUE_KEY
        self._redis_url = redis_url or settings.REDIS_URL
        self._concurrency = max(1, int(concurrency or settings.JOB_WORKER_CONCURRENCY))
        self._memory_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._handlers: dict[str, JobHandler] = {}
        self._workers: list[asyncio.Task] = []
        self._stop_event = asyncio.Event()

        self._redis = None
        self._backend = "memory"
        if self._redis_url:
            try:
                import redis.asyncio as redis_async  # type: ignore

                self._redis = redis_async.from_url(self._redis_url, decode_responses=True)
                self._backend = "redis"
            except Exception as exc:  # pragma: no cover - optional runtime dependency
                logger.warning("Redis queue unavailable; falling back to in-memory queue: %s", exc)

    @property
    def backend(self) -> str:
        return self._backend

    def register_handler(self, kind: str, handler: JobHandler) -> None:
        self._handlers[kind] = handler

    async def start(self) -> None:
        if self._workers:
            return
        self._stop_event.clear()
        for index in range(self._concurrency):
            task = asyncio.create_task(self._worker_loop(index + 1))
            self._workers.append(task)
        logger.info("Job queue started backend=%s workers=%s", self._backend, self._concurrency)

    async def stop(self) -> None:
        if not self._workers:
            return
        self._stop_event.set()
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:
                pass
        logger.info("Job queue stopped backend=%s", self._backend)

    async def enqueue(
        self,
        *,
        kind: str,
        job_id: str,
        payload: dict[str, Any],
    ) -> None:
        item = {
            "kind": kind,
            "job_id": job_id,
            "payload": payload or {},
        }
        if self._backend == "redis" and self._redis is not None:
            await self._redis.rpush(self._queue_key, json.dumps(item, ensure_ascii=True))
            return
        await self._memory_queue.put(item)

    async def stats(self) -> dict[str, Any]:
        queue_depth = 0
        if self._backend == "redis" and self._redis is not None:
            try:
                queue_depth = int(await self._redis.llen(self._queue_key))
            except Exception:
                queue_depth = 0
        else:
            queue_depth = self._memory_queue.qsize()

        return {
            "backend": self._backend,
            "concurrency": self._concurrency,
            "registered_handlers": sorted(self._handlers.keys()),
            "workers": len(self._workers),
            "queue_depth": queue_depth,
        }

    async def _worker_loop(self, worker_index: int) -> None:
        while not self._stop_event.is_set():
            item = await self._pop_item()
            if not item:
                continue

            kind = str(item.get("kind") or "").strip()
            job_id = str(item.get("job_id") or "").strip()
            payload = item.get("payload") or {}

            handler = self._handlers.get(kind)
            if not handler:
                await self._runtime.fail(job_id, f"No queue handler registered for kind '{kind}'")
                logger.error("Job handler missing kind=%s job_id=%s worker=%s", kind, job_id, worker_index)
                continue

            logger.info("Job worker=%s running kind=%s job_id=%s", worker_index, kind, job_id)
            await self._runtime.run_job(job_id, lambda current_job_id: handler(current_job_id, payload))

    async def _pop_item(self) -> dict[str, Any] | None:
        if self._backend == "redis" and self._redis is not None:
            try:
                result = await self._redis.blpop(self._queue_key, timeout=1)
            except Exception as exc:
                logger.warning("Redis queue pop failed: %s", exc)
                await asyncio.sleep(0.5)
                return None
            if not result:
                return None
            _key, raw_payload = result
            try:
                return json.loads(raw_payload)
            except Exception:
                logger.warning("Dropped malformed queue payload from Redis")
                return None

        try:
            return await asyncio.wait_for(self._memory_queue.get(), timeout=1.0)
        except asyncio.TimeoutError:
            return None


def get_job_queue(request: Request) -> JobQueue:
    queue = getattr(request.app.state, "job_queue", None)
    if queue is None:
        raise RuntimeError("Job queue is not initialized on app.state")
    return queue
