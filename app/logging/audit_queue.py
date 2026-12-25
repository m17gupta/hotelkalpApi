import asyncio
import logging
from typing import Any

from app.core.config import get_settings
from app.db.models import AuditEventModel
from app.db.session import get_session_factory

logger = logging.getLogger(__name__)

MAX_QUEUE_SIZE = 5000
BATCH_SIZE = 50
FLUSH_INTERVAL_SECONDS = 1.0


class AuditBatchQueue:
    """Asynchronous bounded batch queue for logging request audit events to Postgres
    without stalling the async event loop.
    """

    def __init__(self, maxsize: int = MAX_QUEUE_SIZE):
        self._maxsize = maxsize
        self._queue: asyncio.Queue[dict[str, Any]] | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    @property
    def queue(self) -> asyncio.Queue[dict[str, Any]]:
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=self._maxsize)
        return self._queue

    def start(self) -> asyncio.Task[None] | None:
        """Start the background worker task."""
        try:
            if not get_settings().enable_audit_events:
                return None
        except Exception:
            return None
        self._stopped = False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None

        if self._task is None or self._task.done():
            self._task = loop.create_task(self._worker_loop())
        return self._task

    async def stop(self) -> None:
        """Gracefully stop worker task and flush all remaining queued items."""
        self._stopped = True
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self._flush_all_remaining()

    def enqueue(self, event_data: dict[str, Any]) -> bool:
        """Enqueue an audit event for batch background writing.
        Non-blocking, never stalls the event loop.
        """
        try:
            if not get_settings().enable_audit_events:
                return False
        except Exception:
            return False
        # Lazily start worker if loop is running and task is not active
        if (self._task is None or self._task.done()) and not self._stopped:
            try:
                self.start()
            except Exception:
                pass

        try:
            self.queue.put_nowait(event_data)
            return True
        except asyncio.QueueFull:
            logger.warning(
                "Audit log queue is full (%d items); dropping audit event to preserve server stability",
                self._maxsize,
            )
            return False
        except Exception as exc:
            logger.warning("Failed to enqueue audit event: %s", exc)
            return False

    async def _worker_loop(self) -> None:
        """Background loop that drains items in batches and writes them via a thread."""
        while not self._stopped:
            try:
                batch: list[dict[str, Any]] = []
                try:
                    item = await asyncio.wait_for(
                        self.queue.get(), timeout=FLUSH_INTERVAL_SECONDS
                    )
                    batch.append(item)
                    self.queue.task_done()
                except TimeoutError:
                    continue
                except asyncio.CancelledError:
                    break

                # Drain additional queued items up to BATCH_SIZE
                while len(batch) < BATCH_SIZE:
                    try:
                        item = self.queue.get_nowait()
                        batch.append(item)
                        self.queue.task_done()
                    except asyncio.QueueEmpty:
                        break

                if batch:
                    await asyncio.to_thread(self._write_batch_to_db, batch)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("Unexpected error in audit batch worker loop: %s", exc)
                await asyncio.sleep(0.5)

    async def _flush_all_remaining(self) -> None:
        """Drain and flush all remaining items in the queue."""
        if self._queue is None:
            return
        batch: list[dict[str, Any]] = []
        while not self._queue.empty():
            try:
                item = self._queue.get_nowait()
                batch.append(item)
                self._queue.task_done()
            except asyncio.QueueEmpty:
                break

        if batch:
            try:
                await asyncio.to_thread(self._write_batch_to_db, batch)
            except Exception:
                logger.exception("Failed to flush remaining audit events on shutdown")

    def _write_batch_to_db(self, batch: list[dict[str, Any]]) -> None:
        """Synchronously persist a batch of audit events using a shared session factory."""
        if not batch:
            return

        try:
            settings = get_settings()
            factory = get_session_factory(settings.database_url)
            session = factory()
            models = []
            try:
                for item in batch:
                    raw_tenant = item.get("tenant_id")
                    is_platform = raw_tenant in (None, "", "platform_control")
                    safe_tenant_id = None if is_platform else raw_tenant
                    tenant_name = item.get("tenant_name") or ("platform_control" if raw_tenant == "platform_control" else None)
                    models.append(
                        AuditEventModel(
                            tenant_id=safe_tenant_id,
                            tenant_name=tenant_name,
                            actor_user_id=item.get("actor_user_id") or "anonymous",
                            actor_email=item.get("actor_email"),
                            action=item.get("action", "api.request.mutation"),
                            description=item.get("description"),
                            subject_type=item.get("subject_type", "api_endpoint"),
                            subject_id=item.get("subject_id", ""),
                            request_path=item.get("request_path"),
                            request_method=item.get("request_method"),
                            status_code=item.get("status_code"),
                            ip_address=item.get("ip_address"),
                            user_agent=item.get("user_agent"),
                            metadata_json=item.get("metadata_json") or {},
                        )
                    )
                session.add_all(models)
                session.commit()
            except Exception:
                session.rollback()
                # Isolate any single row with a bad tenant_id FK instead of wiping
                # tenant attribution for every valid event in the batch.
                for model in models:
                    try:
                        session.add(model)
                        session.commit()
                    except Exception:
                        session.rollback()
                        try:
                            model.tenant_id = None
                            session.add(model)
                            session.commit()
                        except Exception:
                            session.rollback()
                            logger.exception("Failed to commit single audit event (action=%s)", model.action)
            finally:
                session.close()
        except Exception:
            logger.exception("Failed to acquire session for audit batch write")


audit_batch_queue = AuditBatchQueue()
