from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.database import get_motor_client
from app.modules.ai_dashboard.services.auth_service import get_current_auth_context, require_super_admin
from app.modules.ai_dashboard.services.usage_service import UsageService, get_usage_service

router = APIRouter(prefix="/api/usage", tags=["Usage & Billing"])


class TenantLimitUpdatePayload(BaseModel):
    workflow_runs: int | None = None
    website_generations: int | None = None
    training_files: int | None = None


def _effective_tenant(auth_context: dict[str, Any], tenant_id: str | None) -> str:
    role = str(auth_context.get("role") or "").strip().lower()
    auth_tenant = str(auth_context.get("tenant_id") or "").strip() or None
    if role == "super_admin":
        selected = str(tenant_id or auth_tenant or "").strip()
        if not selected:
            raise HTTPException(status_code=422, detail="tenant_id is required for super admin usage context")
        return selected
    selected = str(auth_tenant or "").strip()
    if not selected:
        raise HTTPException(status_code=403, detail="Tenant context missing for this account")
    return selected


@router.get("/me")
async def usage_me(
    tenant_id: str | None = Query(None),
    period: str | None = Query(None),
    auth_context: dict = Depends(get_current_auth_context),
    usage: UsageService = Depends(get_usage_service),
):
    effective_tenant = _effective_tenant(auth_context, tenant_id)
    return await usage.get_summary(tenant_id=effective_tenant, period=period)


@router.get("/tenant/{tenant_id}")
async def usage_tenant(
    tenant_id: str,
    period: str | None = Query(None),
    _admin: dict = Depends(require_super_admin),
    usage: UsageService = Depends(get_usage_service),
):
    return await usage.get_summary(tenant_id=tenant_id, period=period)


@router.put("/tenant/{tenant_id}/limits")
async def update_tenant_limits(
    tenant_id: str,
    payload: TenantLimitUpdatePayload,
    admin_context: dict = Depends(require_super_admin),
    usage: UsageService = Depends(get_usage_service),
):
    current = await usage.get_limits(tenant_id)
    next_limits = {
        "workflow_runs": current.get("workflow_runs", usage.default_limits()["workflow_runs"]),
        "website_generations": current.get("website_generations", usage.default_limits()["website_generations"]),
        "training_files": current.get("training_files", usage.default_limits()["training_files"]),
    }
    if payload.workflow_runs is not None:
        next_limits["workflow_runs"] = int(payload.workflow_runs)
    if payload.website_generations is not None:
        next_limits["website_generations"] = int(payload.website_generations)
    if payload.training_files is not None:
        next_limits["training_files"] = int(payload.training_files)

    limits = await usage.set_limits(
        tenant_id=tenant_id,
        limits=next_limits,
        updated_by=str(admin_context.get("username") or "system"),
    )
    return {
        "tenant_id": tenant_id,
        "limits": limits,
    }


@router.get("/tenants")
async def usage_tenant_list(
    q: str | None = Query(None),
    period: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    skip: int = Query(0, ge=0),
    _admin: dict = Depends(require_super_admin),
    usage: UsageService = Depends(get_usage_service),
    client: AsyncIOMotorClient = Depends(get_motor_client),
):
    master_db = client[settings.MONGODB_DB]
    query: dict[str, Any] = {}
    if q:
        query = {"$or": [{"tenant_id": {"$regex": q, "$options": "i"}}, {"company_name": {"$regex": q, "$options": "i"}}]}

    docs = (
        await master_db["onboarded_businesses"]
        .find(query, {"tenant_id": 1, "company_name": 1, "admin_email": 1, "status": 1})
        .sort("created_at", -1)
        .skip(skip)
        .limit(limit)
        .to_list(length=limit)
    )

    items = []
    for doc in docs:
        tenant_id = str(doc.get("tenant_id") or "").strip()
        if not tenant_id:
            continue
        summary = await usage.get_summary(tenant_id=tenant_id, period=period)
        items.append(
            {
                "tenant_id": tenant_id,
                "company_name": str(doc.get("company_name") or "").strip() or tenant_id,
                "admin_email": str(doc.get("admin_email") or "").strip() or None,
                "status": str(doc.get("status") or "").strip() or None,
                "usage": summary,
            }
        )

    return {
        "period": period or usage.current_period(),
        "count": len(items),
        "items": items,
    }
