from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status

from app.core.config import Settings
from app.core.security import SessionContext

ALLOWED_CONTROL_TABLES = frozenset(
    {
        "audit_events",
        "health_observations",
        "operational_jobs",
        "operational_resources",
        "provisioning_workflows",
        "sync_checkpoints",
        "sync_connections",
        "sync_run_attempts",
        "sync_runs",
    }
)

ALLOWED_BUSINESS_COLLECTIONS = frozenset(
    {
        "business_blueprints_v2",
        "collections",
        "site_pages",
    }
)

SENSITIVE_KEY_PARTS = (
    "api_key",
    "authorization",
    "connection_string",
    "credential",
    "encrypted",
    "encryption_key",
    "password",
    "private_key",
    "refresh_token",
    "secret",
    "smtp_password",
    "token",
)

REDACTED = "[REDACTED]"


def require_explorer_enabled(settings: Settings) -> None:
    if not settings.database_explorer_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Database explorer is disabled.",
        )


def require_platform_database_scope(session: SessionContext) -> None:
    if session.role not in {"platform_owner", "platform_admin", "super_admin"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Control database inspection is limited to platform operators.",
        )


def resolve_business_database(session: SessionContext) -> str:
    database_name = str(session.tenant_db_name or "")
    if not database_name or database_name == "platform_control":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Select an authorized Business before inspecting document data.",
        )
    return database_name


def require_allowed_control_table(table_name: str) -> None:
    if table_name not in ALLOWED_CONTROL_TABLES:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Control table is not available in the database explorer.",
        )


def require_allowed_business_collection(collection_name: str) -> None:
    if collection_name not in ALLOWED_BUSINESS_COLLECTIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Business collection is not available in the database explorer.",
        )


def redact_database_value(value: Any, *, key: str = "") -> Any:
    normalized_key = key.casefold()
    if any(part in normalized_key for part in SENSITIVE_KEY_PARTS):
        return REDACTED if value not in (None, "") else value
    if isinstance(value, dict):
        return {
            item_key: redact_database_value(item_value, key=str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [redact_database_value(item) for item in value]
    return value


def redact_database_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: redact_database_value(value, key=key)
        for key, value in row.items()
    }
