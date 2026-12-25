"""Authorization helpers shared by synchronization surfaces."""

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import SessionContext
from app.db.models import TenantModel
from app.repositories import platform as platform_repository


PLATFORM_ROLES = {"platform_owner", "platform_admin", "super_admin"}
AGENCY_ROLES = {"agency", "agency_admin", "agency_owner"}
TENANT_ROLES = {"tenant_admin", "business_admin", "commerce_admin", "hotel_admin", "travel_admin", "cms_admin"}


def resolve_authorized_tenant(
    db: Session,
    session: SessionContext,
    tenant_slug_or_id: str,
) -> TenantModel:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug_or_id)
    if tenant is None:
        tenant = platform_repository.get_tenant_by_id(db, tenant_slug_or_id)
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Business was not found.",
        )

    if session.role in PLATFORM_ROLES:
        return tenant

    if session.role in AGENCY_ROLES:
        if session.agency_id and str(tenant.agency_id) == str(session.agency_id):
            return tenant
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Selected business is outside the agency scope.",
        )

    if session.role in TENANT_ROLES:
        if str(session.tenant_id) == str(tenant.id):
            return tenant
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Selected business is outside the authenticated tenant scope.",
        )

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Synchronization scope is not available for this role.",
    )


def require_job_tenant(
    session: SessionContext,
    tenant_id: str,
) -> None:
    if session.role in PLATFORM_ROLES or "ops.jobs.execute" in (session.permissions or []):
        return
    if str(session.tenant_id) != str(tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Import job is outside the authenticated tenant scope.",
        )
