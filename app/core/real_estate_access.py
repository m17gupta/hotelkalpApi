"""Business, role, allocation and Blueprint boundary for Real Estate operations."""
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.business_scope import active_business
from app.core.security import SessionContext, get_current_session
from app.db.models import BusinessAllocationModel
from app.db.session import get_db_session
from app.services import capability_policy
from app.services.capabilities import enabled_verticals


RESOURCES = {
    "properties": ("properties", "listings"), "companies": ("properties", "projects"),
    "case_studies": ("properties", "listings"), "microsites": ("properties", "listings"),
    "leads": ("crm", "leads"), "enquiries": ("crm", "leads"),
    "site_visits": ("crm", "visits"), "overview": ("analytics", "overview"),
    "settings": ("properties", "listings"),
}


def resource_enabled(resource, modules, allocation):
    group, key = RESOURCES[resource]
    module = "real_estate." + group
    if modules is not None and not {"real_estate", module, "real_estate."+resource}.intersection(modules):
        return False
    if allocation is None:
        return modules is not None
    return ("real_estate" in (allocation.assigned_packs_json or [])
            and (allocation.modules_json or {}).get(module) is True
            and (allocation.features_json or {}).get(module+"."+key) is True)


def require_real_estate_business(
    request: Request,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
) -> SessionContext:
    tenant = active_business(db, session)
    if "real_estate" not in enabled_verticals(tenant.vertical_packs):
        raise HTTPException(403, "Real Estate is not enabled for this business.")
    allocation = db.get(BusinessAllocationModel, tenant.id)
    modules, _, _ = capability_policy.read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name)
    allowed = {key for key in RESOURCES if resource_enabled(key, modules, allocation)}
    path = request.url.path.split("/real-estate/")[-1]
    resource = "settings" if path == "workspace/settings" else path.split("/")[0]
    if not allowed or (path != "workspace/access" and resource not in allowed):
        raise HTTPException(403, "Real Estate resource unavailable.")
    if resource == "site_visits" and request.method == "POST":
        if not {"leads", "properties"} <= allowed or not {
            "real_estate.crm.read", "real_estate.resources.read"
        }.issubset(session.permissions or []):
            raise HTTPException(403, "Lead and property access required.")
    request.state.estate_resources = allowed
    return session
