from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from pymongo.errors import PyMongoError

from app.modules.ai_dashboard.services.auth_service import get_current_auth_context, require_write_access
from app.modules.ai_dashboard.services.tenant_settings_service import TenantSettingsService, get_tenant_settings_service

router = APIRouter(prefix="/api/settings/tenant", tags=["Tenant Settings"])


class TenantSettingsPayload(BaseModel):
    tenant_id: str | None = None
    model_config = ConfigDict(extra="allow")


def _resolve_tenant(auth_context: dict[str, Any], requested_tenant: str | None) -> str:
    role = str(auth_context.get("role") or "").strip().lower()
    auth_tenant = str(auth_context.get("tenant_id") or "").strip() or None

    if role == "super_admin":
        tenant = str(requested_tenant or auth_tenant or "").strip()
        if not tenant:
            raise HTTPException(status_code=422, detail="tenant_id is required for super admin context")
        return tenant

    if not auth_tenant:
        raise HTTPException(status_code=403, detail="Tenant context missing for this account")
    if requested_tenant and requested_tenant != auth_tenant:
        raise HTTPException(status_code=403, detail="Cannot access another tenant context")
    return auth_tenant


@router.get("")
async def get_tenant_settings(
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(get_current_auth_context),
    service: TenantSettingsService = Depends(get_tenant_settings_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        settings = await service.get_settings(tenant_id=effective_tenant)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while loading tenant settings: {exc}") from exc
    return {"tenant_id": effective_tenant, "settings": settings}


@router.put("")
async def update_tenant_settings(
    payload: TenantSettingsPayload = Body(...),
    auth_context: dict = Depends(require_write_access),
    service: TenantSettingsService = Depends(get_tenant_settings_service),
):
    raw = payload.model_dump(exclude_none=False)
    requested_tenant = str(raw.pop("tenant_id") or "").strip() or None
    effective_tenant = _resolve_tenant(auth_context, requested_tenant)
    try:
        updated = await service.update_settings(
            tenant_id=effective_tenant,
            payload=raw,
            updated_by=str(auth_context.get("username") or "system"),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while updating tenant settings: {exc}") from exc
    return {"status": "updated", "tenant_id": effective_tenant, "settings": updated}
