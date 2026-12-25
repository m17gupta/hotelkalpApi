from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from pymongo.errors import PyMongoError

from app.modules.ai_dashboard.services.auth_service import get_current_auth_context, require_write_access
from app.modules.ai_dashboard.services.commerce_service import CommerceService, get_commerce_service

router = APIRouter(prefix="/api/commerce", tags=["Commerce"])


class TenantScopedMutation(BaseModel):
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


def _as_payload_dict(payload: TenantScopedMutation) -> tuple[str | None, dict[str, Any]]:
    raw = payload.model_dump(exclude_none=False)
    tenant_id = str(raw.pop("tenant_id") or "").strip() or None
    return tenant_id, raw


@router.get("/products")
async def list_products(
    tenant_id: str | None = Query(None),
    q: str | None = Query(None),
    category: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    skip: int = Query(0, ge=0),
    auth_context: dict = Depends(get_current_auth_context),
    service: CommerceService = Depends(get_commerce_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        return await service.list_products(
            tenant_id=effective_tenant,
            q=q,
            category=category,
            status=status,
            limit=limit,
            skip=skip,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while listing products: {exc}") from exc


@router.post("/products")
async def create_product(
    payload: TenantScopedMutation = Body(...),
    auth_context: dict = Depends(require_write_access),
    service: CommerceService = Depends(get_commerce_service),
):
    tenant_id, data = _as_payload_dict(payload)
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        created = await service.create_product(
            tenant_id=effective_tenant,
            payload=data,
            requested_by=str(auth_context.get("username") or "system"),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while creating product: {exc}") from exc
    return {"status": "created", "tenant_id": effective_tenant, "item": created}


@router.get("/products/{product_id}")
async def get_product(
    product_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(get_current_auth_context),
    service: CommerceService = Depends(get_commerce_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        item = await service.get_product(tenant_id=effective_tenant, product_id=product_id)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while reading product: {exc}") from exc
    return {"tenant_id": effective_tenant, "item": item}


@router.put("/products/{product_id}")
async def update_product(
    product_id: str,
    payload: TenantScopedMutation = Body(...),
    auth_context: dict = Depends(require_write_access),
    service: CommerceService = Depends(get_commerce_service),
):
    tenant_id, data = _as_payload_dict(payload)
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        item = await service.update_product(
            tenant_id=effective_tenant,
            product_id=product_id,
            payload=data,
            requested_by=str(auth_context.get("username") or "system"),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while updating product: {exc}") from exc
    return {"status": "updated", "tenant_id": effective_tenant, "item": item}


@router.delete("/products/{product_id}")
async def delete_product(
    product_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(require_write_access),
    service: CommerceService = Depends(get_commerce_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        result = await service.delete_product(tenant_id=effective_tenant, product_id=product_id)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while deleting product: {exc}") from exc
    return {"tenant_id": effective_tenant, **result}


@router.get("/categories")
async def list_categories(
    tenant_id: str | None = Query(None),
    q: str | None = Query(None),
    category_type: str | None = Query(None, alias="type"),
    include_counts: bool = Query(True, alias="includeCounts"),
    limit: int = Query(200, ge=1, le=500),
    skip: int = Query(0, ge=0),
    auth_context: dict = Depends(get_current_auth_context),
    service: CommerceService = Depends(get_commerce_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        return await service.list_categories(
            tenant_id=effective_tenant,
            q=q,
            category_type=category_type,
            include_counts=include_counts,
            limit=limit,
            skip=skip,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while listing categories: {exc}") from exc


@router.post("/categories")
async def create_category(
    payload: TenantScopedMutation = Body(...),
    auth_context: dict = Depends(require_write_access),
    service: CommerceService = Depends(get_commerce_service),
):
    tenant_id, data = _as_payload_dict(payload)
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        item = await service.create_category(
            tenant_id=effective_tenant,
            payload=data,
            requested_by=str(auth_context.get("username") or "system"),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while creating category: {exc}") from exc
    return {"status": "created", "tenant_id": effective_tenant, "item": item}


@router.put("/categories/{category_id}")
async def update_category(
    category_id: str,
    payload: TenantScopedMutation = Body(...),
    auth_context: dict = Depends(require_write_access),
    service: CommerceService = Depends(get_commerce_service),
):
    tenant_id, data = _as_payload_dict(payload)
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        item = await service.update_category(
            tenant_id=effective_tenant,
            category_id=category_id,
            payload=data,
            requested_by=str(auth_context.get("username") or "system"),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while updating category: {exc}") from exc
    return {"status": "updated", "tenant_id": effective_tenant, "item": item}


@router.delete("/categories/{category_id}")
async def delete_category(
    category_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(require_write_access),
    service: CommerceService = Depends(get_commerce_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        result = await service.delete_category(tenant_id=effective_tenant, category_id=category_id)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while deleting category: {exc}") from exc
    return {"tenant_id": effective_tenant, **result}


@router.get("/orders")
async def list_orders(
    tenant_id: str | None = Query(None),
    q: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    skip: int = Query(0, ge=0),
    auth_context: dict = Depends(get_current_auth_context),
    service: CommerceService = Depends(get_commerce_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        return await service.list_orders(
            tenant_id=effective_tenant,
            q=q,
            status=status,
            limit=limit,
            skip=skip,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while listing orders: {exc}") from exc


@router.post("/orders")
async def create_or_update_order(
    payload: TenantScopedMutation = Body(...),
    auth_context: dict = Depends(require_write_access),
    service: CommerceService = Depends(get_commerce_service),
):
    tenant_id, data = _as_payload_dict(payload)
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        item = await service.create_order(
            tenant_id=effective_tenant,
            payload=data,
            requested_by=str(auth_context.get("username") or "system"),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while saving order: {exc}") from exc
    return {"status": "saved", "tenant_id": effective_tenant, "item": item}


@router.put("/orders/{order_id}")
async def update_order(
    order_id: str,
    payload: TenantScopedMutation = Body(...),
    auth_context: dict = Depends(require_write_access),
    service: CommerceService = Depends(get_commerce_service),
):
    tenant_id, data = _as_payload_dict(payload)
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        item = await service.update_order(
            tenant_id=effective_tenant,
            order_id=order_id,
            payload=data,
            requested_by=str(auth_context.get("username") or "system"),
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while updating order: {exc}") from exc
    return {"status": "updated", "tenant_id": effective_tenant, "item": item}


@router.delete("/orders/{order_id}")
async def delete_order(
    order_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(require_write_access),
    service: CommerceService = Depends(get_commerce_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        result = await service.delete_order(tenant_id=effective_tenant, order_id=order_id)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while deleting order: {exc}") from exc
    return {"tenant_id": effective_tenant, **result}
