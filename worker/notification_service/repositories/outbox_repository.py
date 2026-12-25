import logging
from datetime import datetime, UTC, timedelta
from typing import List, Dict, Any
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session
from app.db.models import OutboxEventModel
from app.services.email_automations import observe_event
from app.db.session import get_session_factory
from app.core.config import get_settings
from app.db.mongo import get_runtime_mongo_database
from ..config.settings import settings

logger = logging.getLogger(__name__)

class OutboxRepository:
    """
    OutboxRepository coordinates saving and retrieving outbox events to/from the database.
    """
    def __init__(self, db_session: Session = None):
        self._db_session = db_session

    def _get_session(self) -> Session:
        if self._db_session:
            return self._db_session
        session_factory = get_session_factory(settings.database_url)
        return session_factory()

    def get_pending_events(self, limit: int = 100) -> List[Dict[str, Any]]:
        """
        Retrieves pending events from the outbox table.
        """
        session = self._get_session()
        try:
            stmt = (
                select(OutboxEventModel)
                .where(OutboxEventModel.status == "pending")
                .order_by(OutboxEventModel.created_at.asc())
                .limit(limit)
            )
            events = session.scalars(stmt).all()
            
            result = []
            for event in events:
                result.append({
                    "event_id": event.id,
                    "event_type": event.event_name,
                    "tenant_id": event.tenant_id or "default",
                    "timestamp": event.created_at.isoformat() if event.created_at else datetime.now(UTC).isoformat(),
                    "payload": event.payload_json or {}
                })
            return result
        except Exception:
            logger.error("Outbox fetch failed code=outbox_fetch_failed")
            return []
        finally:
            if not self._db_session:
                session.close()

    def observe_email_automations(self, event_id: str, tenant_id: str) -> list[dict]:
        """Record deduplicated observe-only rule evidence; never stage or send."""
        if not event_id or not tenant_id or tenant_id == "default":
            return []
        session = self._get_session()
        try:
            app_settings = get_settings()
            return observe_event(
                session, tenant_id=tenant_id, source_event_id=event_id,
                settings=app_settings,
                template_database=get_runtime_mongo_database(app_settings),
            )
        except (OperationalError, ProgrammingError):
            session.rollback()
            logger.info("Email automation observation tables are not available yet")
            return []
        except Exception:
            session.rollback()
            logger.error("Email automation evaluation failed code=automation_evaluation_failed event=%s", event_id)
            return []
        finally:
            if not self._db_session:
                session.close()

    def mark_as_processing(self, event_ids: List[str]) -> None:
        """
        Marks outbox events as being processed to avoid duplicate delivery.
        """
        if not event_ids:
            return
        session = self._get_session()
        try:
            stmt = (
                update(OutboxEventModel)
                .where(OutboxEventModel.id.in_(event_ids))
                .values(status="processing")
            )
            session.execute(stmt)
            session.commit()
        except Exception:
            session.rollback()
            logger.error("Outbox processing transition failed code=outbox_processing_failed")
        finally:
            if not self._db_session:
                session.close()

    def mark_as_sent(self, event_ids: List[str]) -> None:
        """
        Marks outbox events as successfully processed. Channel delivery has its
        own evidence and must not be inferred from this outbox status.
        """
        if not event_ids:
            return
        session = self._get_session()
        try:
            stmt = (
                update(OutboxEventModel)
                .where(OutboxEventModel.id.in_(event_ids))
                .values(status="processed", published_at=datetime.now(UTC).isoformat())
            )
            session.execute(stmt)
            session.commit()
        except Exception:
            session.rollback()
            logger.error("Outbox completion transition failed code=outbox_completion_failed")
        finally:
            if not self._db_session:
                session.close()

    def mark_as_failed(self, event_ids: List[str], error_message: str) -> None:
        """
        Marks outbox events as failed with an error message.
        """
        if not event_ids:
            return
        session = self._get_session()
        try:
            stmt = (
                update(OutboxEventModel)
                .where(OutboxEventModel.id.in_(event_ids))
                .values(status="failed", published_at=f"Error: {error_message[:200]}")
            )
            session.execute(stmt)
            session.commit()
        except Exception:
            session.rollback()
            logger.error("Outbox failure transition failed code=outbox_failure_persist_failed")
        finally:
            if not self._db_session:
                session.close()

    def reclaim_stuck_events(self, timeout_seconds: int = 300) -> int:
        """
        Finds events that have been in 'processing' status for longer than timeout_seconds
        and resets them to 'pending' so they can be retried.
        """
        session = self._get_session()
        try:
            cutoff = datetime.now(UTC) - timedelta(seconds=timeout_seconds)
            stmt = (
                update(OutboxEventModel)
                .where(OutboxEventModel.status == "processing")
                .where(OutboxEventModel.created_at < cutoff)
                .values(status="pending")
            )
            res = session.execute(stmt)
            session.commit()
            return res.rowcount
        except Exception:
            session.rollback()
            logger.error("Outbox reclaim failed code=outbox_reclaim_failed")
            return 0
        finally:
            if not self._db_session:
                session.close()
