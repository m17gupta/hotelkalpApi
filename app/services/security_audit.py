"""Helpers for recording security-sensitive audit events.

Security events are always persisted (they bypass the ``enable_audit_events``
flag) and must never contain passwords or password hashes.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from app.repositories.platform import create_audit_event

logger = logging.getLogger(__name__)


def request_context(request: Request | None) -> dict[str, Any]:
    """Extract client IP, user agent and request info for an audit row."""

    if request is None:
        return {}
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        ip = forwarded.split(",")[0].strip()
    else:
        ip = request.client.host if request.client else None
    return {
        "ip_address": (ip or None) and ip[:45],
        "user_agent": (request.headers.get("user-agent") or "")[:500] or None,
        "request_path": request.url.path[:255],
        "request_method": request.method[:10],
    }


def record_security_event(
    db: Session,
    request: Request | None,
    *,
    action: str,
    actor_user_id: str,
    subject_id: str,
    tenant_id: str | None = None,
    actor_email: str | None = None,
    description: str | None = None,
    metadata: dict[str, Any] | None = None,
    status_code: int | None = None,
    commit: bool = False,
) -> None:
    """Write a security audit event. Never raises into the caller."""

    try:
        create_audit_event(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            actor_email=actor_email,
            action=action,
            subject_type="user",
            subject_id=subject_id[:120],
            description=(description or "")[:255] or None,
            metadata_json=metadata or {},
            status_code=status_code,
            force=True,
            **request_context(request),
        )
        if commit:
            db.commit()
    except Exception:
        logger.exception("Failed to record security audit event %s", action)
        if commit:
            db.rollback()
