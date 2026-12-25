from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.security import SessionContext
from app.db.mongo import get_runtime_mongo_database
from app.db.session import get_db_session
from app.repositories import platform as platform_repository
from app.services.blueprint_v2 import BlueprintService
from app.services.business_configuration_readiness import project_business_configuration_readiness


router = APIRouter()


@router.get("/readiness")
def business_configuration_readiness(
    session: SessionContext = Depends(require_permission("settings.read")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    tenant = platform_repository.get_tenant_by_id(db, str(session.tenant_id or ""))
    if tenant is None or str(tenant.slug) != str(session.tenant_slug):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An authenticated selected business is required.",
        )

    runtime = get_runtime_mongo_database(settings, database_name=str(tenant.mongo_db_name))
    blueprint = BlueprintService(runtime).get(str(tenant.id))
    domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
    return {
        "data": project_business_configuration_readiness(
            tenant_slug=str(tenant.slug),
            display_name=str(tenant.display_name),
            admin_email=tenant.admin_email,
            blueprint=blueprint.model_dump(mode="json") if blueprint else None,
            domains=domains,
        )
    }
