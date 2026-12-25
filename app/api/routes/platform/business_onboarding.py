from fastapi import APIRouter, Depends, HTTPException, status

from app.core.config import get_settings, Settings
from app.core.security import SessionContext, get_current_session
from app.schemas.onboarding_drafts import BusinessOnboardingRequest
from app.services.cms.business_onboarding import (
    scaffold_business_site,
    BusinessOnboardingError,
)

router = APIRouter(prefix="/tenants", tags=["platform - Tenants"])


@router.post("/{tenant_slug}/github", status_code=status.HTTP_201_CREATED)
async def scaffold_site(
    tenant_slug: str,
    payload: BusinessOnboardingRequest,
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
):
    vertical = payload.vertical or getattr(session, "vertical", None) or "cms"
    business_name = payload.business_name or tenant_slug

    try:
        result = scaffold_business_site(
            settings=settings,
            tenant_slug=tenant_slug,
            vertical=vertical,
            business_name=business_name,
            customizations=payload.customizations,
            target_repo_name=payload.target_repo_name,
        )
        return {"data": result, "success": True}
    except BusinessOnboardingError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        )


@router.get("/{tenant_slug}/github/preview")
async def preview_scaffold(
    tenant_slug: str,
    vertical: str = "cms",
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.site_templates import template_lineage
    from app.services.website_provisioning import build_repository_name

    lineage = template_lineage(settings, vertical=vertical)
    repo_name = build_repository_name(settings, tenant_slug=tenant_slug)

    return {
        "data": {
            "tenant_slug": tenant_slug,
            "vertical": vertical,
            "template": lineage,
            "target_repo_name": repo_name,
        },
        "success": True,
    }
