from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pymongo.errors import PyMongoError

from app.modules.ai_dashboard.services.auth_service import get_current_auth_context
from app.modules.ai_dashboard.services.system_log_service import SystemLogService, get_system_log_service

router = APIRouter(prefix="/api/logs", tags=["System Logs"])


def _resolve_tenant_scope(auth_context: dict[str, Any], requested_tenant: str | None) -> str | None:
    role = str(auth_context.get("role") or "").strip().lower()
    auth_tenant = str(auth_context.get("tenant_id") or "").strip() or None
    requested = str(requested_tenant or "").strip() or None

    if role == "super_admin":
        return requested

    if not auth_tenant:
        raise HTTPException(status_code=403, detail="Tenant context missing for this account")
    if requested and requested != auth_tenant:
        raise HTTPException(status_code=403, detail="Cannot access another tenant context")
    return auth_tenant


@router.get("")
async def list_system_logs(
    tenant_id: str | None = Query(None, description="Tenant scope. Super admin can leave empty for all tenants."),
    q: str | None = Query(None, description="Search text"),
    source: str | None = Query(None, description="audit | job | request"),
    module: str | None = Query(None, description="Module key like onboarding, commerce, ai, auth"),
    status: str | None = Query(None, description="success | failed | running"),
    role: str | None = Query(None, description="Role filter"),
    actor: str | None = Query(None, description="Username filter"),
    from_ts: str | None = Query(None, description="ISO timestamp lower bound"),
    to_ts: str | None = Query(None, description="ISO timestamp upper bound"),
    include_operations: bool = Query(True, description="Include queue and business activity snapshot"),
    limit: int = Query(100, ge=1, le=500),
    skip: int = Query(0, ge=0),
    auth_context: dict = Depends(get_current_auth_context),
    logs_service: SystemLogService = Depends(get_system_log_service),
):
    effective_tenant = _resolve_tenant_scope(auth_context, tenant_id)
    try:
        payload = await logs_service.list_logs(
            tenant_id=effective_tenant,
            q=q,
            source=source,
            module=module,
            status=status,
            role=role,
            actor=actor,
            from_ts=from_ts,
            to_ts=to_ts,
            limit=limit,
            skip=skip,
            include_operations=include_operations,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while listing system logs: {exc}") from exc

    payload["scope"] = {
        "role": str(auth_context.get("role") or ""),
        "tenant_id": effective_tenant,
        "username": str(auth_context.get("username") or ""),
    }
    return payload
