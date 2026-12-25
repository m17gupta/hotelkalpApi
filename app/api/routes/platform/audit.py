from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session
from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.services.errors import NotFoundError
from app.services.platform import list_audit_events_for_scope, list_outbox_events_for_scope

router = APIRouter()


def _resolve_scope_tenant_slug(session: SessionContext, requested_tenant_slug: str | None) -> str:
    if requested_tenant_slug is None or requested_tenant_slug == session.tenant_id:
        return session.tenant_id
    if "platform.audit.read" in (session.permissions or []) or session.role in {"platform_owner", "platform_admin", "super_admin"}:
        return requested_tenant_slug
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied for requested tenant scope.")


@router.get("/audit")
def audit_log(
    tenant_slug: str | None = None,
    scope: str = Query(default="current", pattern="^(current|fleet)$"),
    search: str | None = Query(default=None, max_length=160),
    action: str | None = Query(default=None, max_length=120),
    actor: str | None = Query(default=None, max_length=255),
    subject_type: str | None = Query(default=None, max_length=120),
    subject_id: str | None = Query(default=None, max_length=120),
    event_status: str | None = Query(default=None, pattern="^(success|failure)$"),
    correlation_id: str | None = Query(default=None, max_length=160),
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: SessionContext = Depends(require_permission("platform.audit.read")),
    db: Session = Depends(get_db_session),
):
    scope_tenant_slug = _resolve_scope_tenant_slug(session, tenant_slug)
    try:
        include_all = scope == "fleet"
        if include_all and "platform.audit.read" not in (session.permissions or []) and session.role not in {"platform_owner", "platform_admin", "super_admin"}:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Fleet audit scope requires a platform role or permission.")
        events, total = list_audit_events_for_scope(
            db, tenant_slug=scope_tenant_slug, include_all_tenants=include_all,
            search=search, action=action, actor=actor, subject_type=subject_type,
            subject_id=subject_id, status=event_status, correlation_id=correlation_id,
            created_from=created_from, created_to=created_to, limit=limit, offset=offset,
        )
        return {
            "tenant_id": scope_tenant_slug,
            "scope": scope,
            "events": events,
            "pagination": {"limit": limit, "offset": offset, "total": total, "has_more": offset + len(events) < total},
        }
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/outbox")
def outbox(
    tenant_slug: str | None = None,
    scope: str = Query(default="current", pattern="^(current|fleet)$"),
    search: str | None = Query(default=None, max_length=160),
    event_name: str | None = Query(default=None, max_length=120),
    aggregate_id: str | None = Query(default=None, max_length=120),
    event_status: str | None = Query(default=None, max_length=32),
    correlation_id: str | None = Query(default=None, max_length=160),
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: SessionContext = Depends(require_permission("platform.outbox.read")),
    db: Session = Depends(get_db_session),
):
    scope_tenant_slug = _resolve_scope_tenant_slug(session, tenant_slug)
    try:
        include_all = scope == "fleet"
        if include_all and session.role not in {"platform_owner", "platform_admin", "super_admin"}:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Fleet outbox scope requires a platform role.")
        events, total = list_outbox_events_for_scope(
            db, tenant_slug=scope_tenant_slug, include_all_tenants=include_all,
            search=search, event_name=event_name, aggregate_id=aggregate_id,
            status=event_status, correlation_id=correlation_id,
            created_from=created_from, created_to=created_to, limit=limit, offset=offset,
        )
        return {
            "tenant_id": scope_tenant_slug,
            "scope": scope,
            "events": events,
            "pagination": {"limit": limit, "offset": offset, "total": total, "has_more": offset + len(events) < total},
        }
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
