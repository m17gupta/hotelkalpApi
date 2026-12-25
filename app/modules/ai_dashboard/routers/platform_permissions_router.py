from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.modules.ai_dashboard.services.auth_service import get_current_auth_context
from app.modules.ai_dashboard.services.platform_permission_service import (
    PlatformPermissionService,
    get_platform_permission_service,
)

router = APIRouter(prefix="/api/platform/permissions", tags=["Platform Permissions"])


class PermissionCheckRequest(BaseModel):
    permission_id: str = Field(..., min_length=3)
    enabled_modules: list[str] = Field(default_factory=list)
    required_subscription_min: str | None = None
    subscription_level: str = "starter"
    required_flag: str | None = None
    flags: dict[str, bool] = Field(default_factory=dict)
    required_module: str | None = None


class NavigationResolveRequest(BaseModel):
    enabled_modules: list[str] = Field(default_factory=list)
    subscription_level: str = "starter"
    flags: dict[str, bool] = Field(default_factory=dict)


@router.post("/check")
async def check_permission(
    payload: PermissionCheckRequest,
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: PlatformPermissionService = Depends(get_platform_permission_service),
):
    return service.evaluate_access(
        actor_role=str(auth_context.get("role_profile") or auth_context.get("role") or ""),
        tenant_id=str(auth_context.get("tenant_id") or "") or None,
        permission_id=payload.permission_id,
        enabled_modules=payload.enabled_modules,
        required_subscription_min=payload.required_subscription_min,
        subscription_level=payload.subscription_level,
        required_flag=payload.required_flag,
        flags=payload.flags,
        required_module=payload.required_module,
    )


@router.post("/navigation")
async def resolve_navigation(
    payload: NavigationResolveRequest,
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: PlatformPermissionService = Depends(get_platform_permission_service),
):
    return service.resolve_navigation(
        actor_role=str(auth_context.get("role_profile") or auth_context.get("role") or ""),
        tenant_id=str(auth_context.get("tenant_id") or "") or None,
        enabled_modules=payload.enabled_modules,
        subscription_level=payload.subscription_level,
        flags=payload.flags,
    )


@router.get("/navigation")
async def resolve_navigation_get(
    enabled_modules: str | None = Query(None, description="Comma-separated module keys"),
    subscription_level: str = Query("starter"),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: PlatformPermissionService = Depends(get_platform_permission_service),
):
    modules = [m.strip() for m in str(enabled_modules or "").split(",") if m.strip()]
    return service.resolve_navigation(
        actor_role=str(auth_context.get("role_profile") or auth_context.get("role") or ""),
        tenant_id=str(auth_context.get("tenant_id") or "") or None,
        enabled_modules=modules,
        subscription_level=subscription_level,
        flags={},
    )
