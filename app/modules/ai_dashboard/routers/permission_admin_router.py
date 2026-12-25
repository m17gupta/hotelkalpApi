from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from pymongo.errors import PyMongoError

from app.modules.ai_dashboard.services.auth_service import get_current_auth_context, require_roles
from app.modules.ai_dashboard.services.permission_admin_service import (
    PermissionAdminService,
    get_permission_admin_service,
)

router = APIRouter(prefix="/api/admin/permissions", tags=["Permissions"])


class UserCreatePayload(BaseModel):
    tenant_id: str | None = None
    name: str
    email: str
    role: str = "viewer"
    status: str = "invited"
    password: str | None = None


class UserUpdatePayload(BaseModel):
    tenant_id: str | None = None
    name: str | None = None
    email: str | None = None
    role: str | None = None
    status: str | None = None
    password: str | None = None


class GenericTenantMutation(BaseModel):
    tenant_id: str | None = None
    model_config = ConfigDict(extra="allow")


def _resolve_tenant(auth_context: dict[str, Any], requested_tenant: str | None) -> str:
    role = str(auth_context.get("role") or "").strip().lower()
    auth_tenant = str(auth_context.get("tenant_id") or "").strip() or None
    if role == "super_admin":
        selected = str(requested_tenant or auth_tenant or "").strip()
        if not selected:
            raise HTTPException(status_code=422, detail="tenant_id is required for super admin context")
        return selected
    if not auth_tenant:
        raise HTTPException(status_code=403, detail="Tenant context missing for this account")
    if requested_tenant and requested_tenant != auth_tenant:
        raise HTTPException(status_code=403, detail="Cannot access another tenant context")
    return auth_tenant


@router.get("/contract")
async def get_permission_contract(
    _auth: dict = Depends(get_current_auth_context),
    service: PermissionAdminService = Depends(get_permission_admin_service),
):
    return service.role_contract()


@router.get("/users")
async def list_users(
    tenant_id: str | None = Query(None),
    q: str | None = Query(None),
    role: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(100, ge=1, le=300),
    skip: int = Query(0, ge=0),
    auth_context: dict = Depends(require_roles("super_admin", "business_admin", "business_manager")),
    service: PermissionAdminService = Depends(get_permission_admin_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        if not await service.tenant_exists(effective_tenant):
            raise HTTPException(status_code=404, detail="Tenant not found")
        return await service.list_users(
            tenant_id=effective_tenant,
            q=q,
            role=role,
            status=status,
            limit=limit,
            skip=skip,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while listing users: {exc}") from exc


@router.post("/users")
async def create_user(
    payload: UserCreatePayload = Body(...),
    auth_context: dict = Depends(require_roles("super_admin", "business_admin", "business_manager")),
    service: PermissionAdminService = Depends(get_permission_admin_service),
):
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    try:
        if not await service.tenant_exists(effective_tenant):
            raise HTTPException(status_code=404, detail="Tenant not found")
        item = await service.create_user(
            tenant_id=effective_tenant,
            payload=payload.model_dump(exclude_none=True),
            created_by=str(auth_context.get("username") or "system"),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while creating user: {exc}") from exc
    return {"status": "created", "tenant_id": effective_tenant, "item": item}


@router.put("/users/{user_id}")
async def update_user(
    user_id: str,
    payload: UserUpdatePayload = Body(...),
    auth_context: dict = Depends(require_roles("super_admin", "business_admin", "business_manager")),
    service: PermissionAdminService = Depends(get_permission_admin_service),
):
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    try:
        item = await service.update_user(
            tenant_id=effective_tenant,
            user_id=user_id,
            payload=payload.model_dump(exclude_none=True),
            updated_by=str(auth_context.get("username") or "system"),
            actor_username=str(auth_context.get("username") or ""),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while updating user: {exc}") from exc
    return {"status": "updated", "tenant_id": effective_tenant, "item": item}


@router.delete("/users/{user_id}")
async def delete_user(
    user_id: str,
    payload: GenericTenantMutation | None = Body(None),
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(require_roles("super_admin", "business_admin", "business_manager")),
    service: PermissionAdminService = Depends(get_permission_admin_service),
):
    requested_tenant = tenant_id
    if payload and payload.tenant_id:
        requested_tenant = payload.tenant_id
    effective_tenant = _resolve_tenant(auth_context, requested_tenant)
    try:
        result = await service.delete_user(
            tenant_id=effective_tenant,
            user_id=user_id,
            actor_username=str(auth_context.get("username") or ""),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while deleting user: {exc}") from exc
    return result
