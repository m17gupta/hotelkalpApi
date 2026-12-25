"""Tenant-scoped invitation review and revocation; raw tokens never returned."""
from datetime import UTC, datetime
from fastapi import HTTPException
from sqlalchemy import select, func, update
from app.db.models import ScopeInvitationModel, TenantModel, RolesList
from app.services.identity_access import TENANT_MANAGERS, AGENCY_MANAGERS, PLATFORM_OWNERS, PLATFORM_ROLES, authorize_staff_target
from app.core.permissions import get_permissions_by_role


def managed_tenant(db, session):
    tenant = db.get(TenantModel, session.tenant_id)
    if not session.user_id or tenant is None:
        raise HTTPException(403, "Select a business to manage invitations.")
    if session.role in TENANT_MANAGERS | PLATFORM_OWNERS | {"platform_admin"}:
        return tenant
    if session.role in AGENCY_MANAGERS and str(tenant.agency_id) == str(session.agency_id):
        return tenant
    raise HTTPException(403, "You do not have permission to manage invitations.")


def serialize(row):
    expiry = row.expires_at.replace(tzinfo=UTC) if row.expires_at.tzinfo is None else row.expires_at
    state = "expired" if row.status == "pending" and expiry <= datetime.now(tz=UTC) else row.status
    return {"id": row.id, "email": row.email, "role": row.role_name, "status": state,
            "deliveryStatus": row.delivery_status, "expiresAt": expiry.isoformat(),
            "createdAt": row.created_at.isoformat(), "acceptedAt": row.accepted_at.isoformat() if row.accepted_at else None}


def list_invitations(db, session, *, offset=0, limit=50):
    tenant = managed_tenant(db, session)
    conditions = [ScopeInvitationModel.scope_type == "tenant", ScopeInvitationModel.scope_id == str(tenant.id)]
    rows = db.scalars(select(ScopeInvitationModel).where(*conditions).order_by(ScopeInvitationModel.created_at.desc(),ScopeInvitationModel.id.desc()).offset(offset).limit(limit)).all()
    total = db.scalar(select(func.count()).select_from(ScopeInvitationModel).where(*conditions))
    return {"items": [serialize(row) for row in rows], "total": total, "offset": offset, "limit": limit}


def invitation_detail(db, session, invitation_id):
    tenant = managed_tenant(db, session)
    row = db.scalar(select(ScopeInvitationModel).where(ScopeInvitationModel.id == invitation_id,
                    ScopeInvitationModel.scope_type == "tenant", ScopeInvitationModel.scope_id == str(tenant.id)))
    if row is None:
        raise HTTPException(404, "Invitation not found.")
    return row


def revoke_invitation(db, session, invitation_id):
    row = invitation_detail(db, session, invitation_id)
    if row.status == "revoked":
        return serialize(row)
    result = db.execute(update(ScopeInvitationModel).where(ScopeInvitationModel.id == row.id,
                        ScopeInvitationModel.status == "pending").values(status="revoked", revoked_at=datetime.now(tz=UTC)))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Only a pending invitation can be revoked.")
    db.commit(); db.refresh(row)
    return serialize(row)


def invitation_roles(db, session):
    tenant = managed_tenant(db, session)
    from app.services.access_control import business_permissions, business_permission_policy
    from app.core.permissions import get_membership_permissions
    from app.services.capabilities import enabled_verticals
    policy = business_permission_policy(db, tenant)
    packs = enabled_verticals(tenant.vertical_packs)
    roles = []
    effective_grants = {}
    for role in db.scalars(select(RolesList).order_by(RolesList.role_name)).all():
        if role.role_name == 'staff' and 'hotel' in packs: continue
        if role.role_name in PLATFORM_ROLES | AGENCY_MANAGERS | {'agency_staff','customer','guest','tenant_owner'} or role.agency_id or (role.tenant_id and role.tenant_id != tenant.id):
            continue
        if role.role_name.startswith('hotel_') and 'hotel' not in packs:
            continue
        try:
            authorize_staff_target(db, session, role=role.role_name, tenant_id=str(tenant.id))
            from app.core.hotel_staff import staff_permissions
            grants = set(business_permissions(db, tenant, staff_permissions(role.role_name, get_membership_permissions(db, [role.role_name], str(tenant.id)), tenant.vertical_packs), policy=policy))
            if session.role not in PLATFORM_OWNERS | {"platform_admin"} and not grants.issubset(set(session.permissions or [])):
                continue
            effective_grants[role.role_name] = grants
            names={'tenant_admin':'Business admin','business_admin':'Business admin','staff':'Business staff','tenant_staff':'Business staff','hotel_frontdesk':'Front desk','hotel_housekeeping':'Housekeeping'}
            level='admin' if role.role_name in TENANT_MANAGERS else 'staff'
            roles.append({"id": role.role_name, "name": names.get(role.role_name, role.role_name.replace("_", " ").title()),
                          'scope':'business','level':level,'permissionCount':len(grants),
                          'summary':'Manage this business and its team' if level=='admin' else 'Work within the assigned business permissions'})
        except HTTPException:
            continue
    if 'hotel' in packs and not any(row['id']=='hotel_housekeeping' for row in roles):
        grants=set(business_permissions(db, tenant, get_membership_permissions(db, ['hotel_housekeeping'], str(tenant.id)), policy=policy))
        if grants.issubset(set(session.permissions or [])):
            authorize_staff_target(db,session,role='hotel_housekeeping',tenant_id=str(tenant.id))
            effective_grants['hotel_housekeeping'] = grants
            roles.append({'id':'hotel_housekeeping','name':'Housekeeping','scope':'business','level':'staff','permissionCount':len(grants),'summary':'View rooms, update room status and receive housekeeping notifications'})
    # Legacy aliases with identical grants are one choice, without changing stored assignments.
    if any(row['id']=='tenant_staff' for row in roles) and effective_grants.get('staff') != effective_grants.get('tenant_staff'):
        for row in roles:
            if row['id']=='staff':
                row['name']='Extended business staff'
                row['summary']='Additional business permissions beyond the standard staff role'
    selected=[]
    for row in sorted(roles,key=lambda row:(row['level']!='admin',row['id'] not in {'business_admin','tenant_staff'},row['name'])):
        if any(previous['name']==row['name'] and effective_grants.get(previous['id'])==effective_grants.get(row['id']) for previous in selected):continue
        selected.append(row)
    return {"items": selected, 'scope':'business', 'businessName':tenant.display_name}
