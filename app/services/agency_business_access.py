"""A shared business never exposes the other businesses of either agency."""
from sqlalchemy import inspect, select
from app.db.models import AgencyBusinessAccessModel

SHARED_BUSINESS_ROLES = {'business_admin', 'tenant_staff', 'hotel_frontdesk', 'hotel_housekeeping'}


def available(db):
    return inspect(db.get_bind()).has_table(AgencyBusinessAccessModel.__tablename__)


def shared_businesses(db, agency_id):
    if not agency_id or not available(db):
        return []
    return db.scalars(select(AgencyBusinessAccessModel).where(
        AgencyBusinessAccessModel.agency_id == str(agency_id), AgencyBusinessAccessModel.status == 'active',
        AgencyBusinessAccessModel.role_name.in_(SHARED_BUSINESS_ROLES))).all()


def shared_role(db, agency_id, tenant_id):
    if not agency_id or not available(db):
        return None
    return db.scalar(select(AgencyBusinessAccessModel.role_name).where(
        AgencyBusinessAccessModel.agency_id == str(agency_id), AgencyBusinessAccessModel.tenant_id == str(tenant_id),
        AgencyBusinessAccessModel.status == 'active', AgencyBusinessAccessModel.role_name.in_(SHARED_BUSINESS_ROLES)))
