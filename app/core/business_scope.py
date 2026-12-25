"""Recheck the server-selected scope before protected reads or mutations."""
from fastapi import HTTPException

from app.db.models import BusinessLifecycleModel, TenantModel


def active_business(db, session, *permissions):
    if not session.user_id:
        raise HTTPException(401, "Authentication required.")
    if (session.role_context_role or session.role in {"guest", "customer"}
            or not session.tenant_id or session.tenant_id == "platform_control"
            or not set(permissions).issubset(session.permissions or [])):
        raise HTTPException(403, "Select a permitted business and role.")
    # get_current_session resolves shared agency access to a scoped role.
    tenant = db.get(TenantModel, session.tenant_id)
    if (not tenant or tenant.slug != session.tenant_slug or not tenant.mongo_db_name
            or tenant.mongo_db_name != session.tenant_db_name
            or (session.role in {"agency", "agency_owner", "agency_admin", "agency_staff"}
                and (not session.agency_id or session.agency_id != tenant.agency_id))):
        raise HTTPException(403, "Select an authorized business.")
    state = db.get(BusinessLifecycleModel, tenant.id)
    if state and state.status != "active":
        raise HTTPException(403, "Business unavailable.")
    return tenant
