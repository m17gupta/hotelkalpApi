from __future__ import annotations

from typing import Any

from .db import db_session_context
from .events import BaseEvent
from app.core.config import get_settings
from app.services.email_delivery import queue_dispatch
from app.services.email_dispatches import recipient_hash, stage_event_dispatch


def stage_fixed_canary(
    event: BaseEvent, *, template_key: str, audience_kind: str,
    recipients: list[str], context: dict[str, Any], work_key: str,
) -> bool:
    settings = get_settings()
    if not (
        settings.email_dispatch_queue_enabled
        and settings.email_delivery_worker_enabled
        and event.tenant_id in settings.email_delivery_tenants
    ):
        return False
    with db_session_context() as db:
        for recipient in sorted(set(recipients)):
            recipient_key = recipient_hash(settings, event.tenant_id, recipient)[7:23]
            staged = stage_event_dispatch(
                db, settings=settings, template_database={}, tenant_id=event.tenant_id,
                source_event_id=event.event_id, event_name=event.event_type,
                idempotency_key=f"{work_key}:{event.event_id}:{recipient_key}",
                template_id=f"fixed:{template_key}",
                template_revision_id=f"fixed:{template_key}:v1",
                connection_policy="business_then_fixed_default",
                audience_policy={"kind": audience_kind, "source": "authoritative_event"},
                recipients=[recipient], context=context, actor_id="notification-router",
            )
            if staged.dispatch["status"] == "staged":
                queue_dispatch(
                    db, settings=settings, tenant_id=event.tenant_id,
                    dispatch_id=staged.dispatch["id"], actor_id="notification-router",
                    actor_email=None, reason="Allowlisted notification migration canary.",
                )
    return True
