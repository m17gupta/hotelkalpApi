"""Canonical business Access directory queries shared by Access and CRM. No grants."""
from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session
from app.db.models import UserModel, ScopeMembershipModel, ScopeMembershipRoleModel, AgencyBusinessAccessModel
from app.services.identity_access import PLATFORM_OWNERS, AGENCY_MANAGERS
from app.services.agency_business_access import available as shared_access_available, shared_role, SHARED_BUSINESS_ROLES
GLOBAL = PLATFORM_OWNERS | {"platform_admin", "platform_staff"}

def candidate_query(tenant):
    any_membership = exists(select(ScopeMembershipModel.id).where(ScopeMembershipModel.user_id == UserModel.id,
        ScopeMembershipModel.scope_type == 'tenant', ScopeMembershipModel.scope_id == str(tenant.id)))
    active_membership = exists(select(ScopeMembershipModel.id).join(ScopeMembershipRoleModel,
        ScopeMembershipRoleModel.membership_id == ScopeMembershipModel.id).where(ScopeMembershipModel.user_id == UserModel.id,
        ScopeMembershipModel.scope_type == 'tenant', ScopeMembershipModel.scope_id == str(tenant.id),
        ScopeMembershipModel.status == 'active', ScopeMembershipRoleModel.status == 'active'))
    inherited = [UserModel.role.in_(GLOBAL),
        and_(UserModel.role.in_(AGENCY_MANAGERS), UserModel.agency_id == tenant.agency_id),
        and_(UserModel.tenant_id == str(tenant.id), ~any_membership), active_membership]
    db = Session.object_session(tenant)
    if db is not None and shared_access_available(db):
        shared=exists(select(AgencyBusinessAccessModel.id).where(AgencyBusinessAccessModel.agency_id==UserModel.agency_id,
            AgencyBusinessAccessModel.tenant_id==str(tenant.id),AgencyBusinessAccessModel.status=='active',
            AgencyBusinessAccessModel.role_name.in_(SHARED_BUSINESS_ROLES)))
        inherited.append(and_(UserModel.role.in_(AGENCY_MANAGERS),shared))
    return select(UserModel).where(UserModel.role != 'customer',or_(*inherited))


def grant(db, user, tenant):
    if user.role in GLOBAL: return 'platform', [user.role]
    if user.role in AGENCY_MANAGERS and user.agency_id == tenant.agency_id: return 'agency', [user.role]
    member = db.scalar(select(ScopeMembershipModel).where(ScopeMembershipModel.user_id == user.id,
        ScopeMembershipModel.scope_type == 'tenant', ScopeMembershipModel.scope_id == str(tenant.id)))
    if member:
        roles = sorted(db.scalars(select(ScopeMembershipRoleModel.role_name).where(
            ScopeMembershipRoleModel.membership_id == member.id, ScopeMembershipRoleModel.status == 'active')).all())
        return 'membership', roles
    delegated = shared_role(db,user.agency_id,tenant.id) if user.role in AGENCY_MANAGERS else None
    if delegated:return 'agency_delegated',[delegated]
    return 'primary', [user.role]
