"""Caller and subject boundaries for staff account management."""
from fastapi import HTTPException
from sqlalchemy import select
from app.core.authz import ROLE_GRANTS
from app.core.permissions import PLATFORM_AUTHORITY_ROLES
from app.db.models import AgencyModel, RolesList, TenantModel

PLATFORM_OWNERS = {"super_admin", "platform_owner"}
PLATFORM_ROLES = PLATFORM_OWNERS | {"platform_admin", "platform_staff"}
AGENCY_MANAGERS = {"agency", "agency_owner", "agency_admin"}
TENANT_MANAGERS = {"tenant_owner", "tenant_admin", "business_admin", "commerce_admin", "hotel_admin", "travel_admin", "cms_admin", "real_estate_admin"}


def authorize_staff_target(db, session, *, role, tenant_id=None, agency_id=None):
    if not session.user_id:
        raise HTTPException(401, "Authentication required to manage staff accounts.")
    # Legacy authority names are aliases of Platform admin, never a higher tier.
    if (session.role in PLATFORM_AUTHORITY_ROLES
            and 'platform.users.manage' in session.permissions
            and not getattr(session, 'role_context_role', None)):
        return
    if role in PLATFORM_ROLES:
        raise HTTPException(403, "Platform accounts are outside your management scope.")
    if session.role in AGENCY_MANAGERS and session.agency_id:
        if tenant_id:
            tenant = db.get(TenantModel, tenant_id)
            if tenant and str(tenant.agency_id) == str(session.agency_id):
                return
        elif agency_id and str(agency_id) == str(session.agency_id) and role in {"agency_staff", "staff"}:
            return
    if session.role in TENANT_MANAGERS and tenant_id and str(tenant_id) == str(session.tenant_id):
        if role != 'tenant_owner' or session.role == "tenant_owner":
            return
    raise HTTPException(403, "The requested account is outside your delegated management scope.")


def authorize_user_creation(db, session, payload):
    role = (payload.role or "customer").strip().lower()
    if role in PLATFORM_AUTHORITY_ROLES:
        role = 'platform_admin'
    if role == "customer":
        # Public customer registration cannot create staff ownership.
        return payload.model_copy(update={"role": "customer", "istenantowner": False})
    if not session.user_id:
        raise HTTPException(401, "Authentication required to create staff accounts.")
    tenant = db.scalar(select(TenantModel).where(TenantModel.slug == payload.tenant_slug)) if payload.tenant_slug else None
    agency = db.scalar(select(AgencyModel).where(AgencyModel.slug == payload.agency_slug)) if payload.agency_slug else None
    if payload.tenant_slug and not tenant or payload.agency_slug and not agency:
        raise HTTPException(404, "Requested account scope does not exist.")
    if payload.tenant_slug and payload.agency_slug:
        raise HTTPException(400, "Choose one account scope.")
    definition = db.scalar(select(RolesList).where(RolesList.role_name == role))
    if role not in ROLE_GRANTS and definition is None:
        raise HTTPException(400, "Role is not registered.")
    if role in PLATFORM_ROLES and (tenant or agency):
        raise HTTPException(400, "Platform accounts cannot have a business or agency binding.")
    if role in AGENCY_MANAGERS | {"agency_staff"} and (not agency or tenant):
        raise HTTPException(400, "An agency account requires its agency scope.")
    if role == "staff" and not tenant and not agency:
        raise HTTPException(400, "A staff account requires either a business or agency scope.")
    if role not in PLATFORM_ROLES | AGENCY_MANAGERS | {"agency_staff", "staff"} and not tenant:
        raise HTTPException(400, "A business account requires its business scope.")
    if definition and ((definition.tenant_id and (not tenant or definition.tenant_id != tenant.id)) or (definition.agency_id and (not agency or definition.agency_id != agency.id))):
        raise HTTPException(403, "Role belongs to a different account scope.")
    authorize_staff_target(db, session, role=role, tenant_id=tenant.id if tenant else None, agency_id=agency.id if agency else None)
    if role not in ROLE_GRANTS and session.role not in PLATFORM_OWNERS | {"platform_admin"}:
        from app.core.permissions import get_membership_permissions
        from app.services.access_control import business_permissions
        if not definition or not definition.tenant_id or not tenant or not set(business_permissions(db, tenant, get_membership_permissions(db, [role], str(tenant.id)))).issubset(set(session.permissions)):
            raise HTTPException(403, "Custom role exceeds your delegated grants.")
    if payload.istenantowner and session.role not in PLATFORM_OWNERS | {"platform_admin", "agency_owner", "tenant_owner"}:
        raise HTTPException(403, "Ownership assignment is not delegated to this role.")
    return payload.model_copy(update={"role": role})
