from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient

from app.modules.ai_dashboard.core.config import settings


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def write_audit_event(
    *,
    client: AsyncIOMotorClient,
    action: str,
    actor: str,
    role: str,
    outcome: str = "success",
    tenant_id: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> str:
    master_db = client[settings.MONGODB_DB]
    doc = {
        "action": action,
        "actor": actor,
        "role": role,
        "tenant_id": tenant_id,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "outcome": outcome,
        "metadata": metadata or {},
        "created_at": _now_iso(),
    }
    inserted = await master_db["audit_events"].insert_one(doc)
    return str(inserted.inserted_id)

