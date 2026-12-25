"""Short-lived, actor-bound role narrowing; never a second user identity."""
from datetime import UTC, datetime, timedelta
from fastapi import HTTPException
from jose import jwt, JWTError
from sqlalchemy import select
from app.core.config import get_settings
from app.core.permissions import get_membership_permissions
from app.db.models import RolesList
from app.services.invitation_management import invitation_roles, managed_tenant
from app.services.identity_access import PLATFORM_ROLES, AGENCY_MANAGERS, authorize_staff_target

HEADER = 'x-kalp-role-context'
AUDIENCE = 'kalptree-role-context'


def role_definition(db, actor, role):
    tenant = managed_tenant(db, actor)
    if actor.role_context_role:
        raise HTTPException(403, 'Return to your own role before selecting another role.')
    definition = db.scalar(select(RolesList).where(RolesList.role_name == role))
    if (not definition and role != 'hotel_housekeeping' or role in PLATFORM_ROLES | AGENCY_MANAGERS | {'agency_staff','guest','customer','tenant_owner'}
        or definition and (definition.agency_id or definition.tenant_id and str(definition.tenant_id) != str(tenant.id))
        or role.startswith('hotel_') and 'hotel' not in str(tenant.vertical_packs).lower()):
        raise HTTPException(403, 'This role is not available in the selected business.')
    authorize_staff_target(db, actor, role=role, tenant_id=str(tenant.id))
    from app.core.hotel_staff import staff_permissions
    from app.services.access_control import business_permissions
    grants = set(business_permissions(db, tenant, staff_permissions(role, get_membership_permissions(db, [role], str(tenant.id)), tenant.vertical_packs)))
    if not grants.issubset(set(actor.permissions or [])):
        raise HTTPException(403, 'The selected role exceeds your current permissions.')
    return sorted(grants)


def property_ceiling(db, actor, property_id):
    """Compatibility hook: Hotel grants are business-wide."""
    return actor


def catalogue(db, actor, property_id):
    tenant=managed_tenant(db,actor)
    if actor.role_context_role: raise HTTPException(403,'Return to your own role to change the preview.')
    scoped=actor
    property_id=None
    items=[]
    for role in invitation_roles(db,actor)['items']:
        try: grants=role_definition(db,scoped,role['id'])
        except HTTPException: continue
        items.append({**role,'permissionCount':len(grants)})
    return {'items':items,'businessId':str(tenant.id),'propertyId':property_id,'mode':'narrowed-role'}


def issue(db, actor, role, property_id):
    property_id=None
    options=catalogue(db,actor,None)
    selected=next((row for row in options['items'] if row['id']==role),None)
    if not selected: raise HTTPException(403,'Select an authorized role from the current business.')
    expiry=datetime.now(UTC)+timedelta(minutes=30)
    token=jwt.encode({'aud':AUDIENCE,'sub':actor.user_id,'business':str(actor.tenant_id),
        'property':property_id,'role':role,'exp':expiry,'actorSession':actor.session_id,
        'credentialRevision':actor.credential_revision},get_settings().jwt_secret,algorithm='HS256')
    from app.repositories.platform import create_audit_event
    create_audit_event(db,tenant_id=actor.tenant_id,actor_user_id=actor.user_id,action='access.role_context.started',
        subject_type='role',subject_id=role,metadata_json={'propertyId':property_id,'expiresAt':expiry.isoformat()})
    db.commit()
    return {'context':token,'role':selected['id'],'name':selected['name'],'expiresAt':expiry.isoformat(),
            'businessId':str(actor.tenant_id),'propertyId':property_id}


def apply(db, actor, request):
    token=request.headers.get(HEADER)
    if not token: return actor
    try: claims=jwt.decode(token,get_settings().jwt_secret,algorithms=['HS256'],audience=AUDIENCE)
    except JWTError: raise HTTPException(403,'Role context expired or invalid. Return to your own role.') from None
    if (claims.get('sub')!=actor.user_id or claims.get('business')!=str(actor.tenant_id)
        or claims.get('property') is not None
        or claims.get('actorSession')!=actor.session_id
        or claims.get('credentialRevision')!=actor.credential_revision):
        raise HTTPException(403,'Role context does not match this account/business or uses a retired Hotel scope. Select the role again.')
    tenant=managed_tenant(db,actor)
    scoped=actor
    grants=role_definition(db,scoped,claims.get('role'))
    path=request.url.path.removeprefix('/api')
    # Identity/SSO/platform operations must use the real role explicitly. A role
    # context cannot mint credentials, switch identities, or bypass its ceiling.
    if path.startswith(('/platform','/admin')) or path.startswith('/auth/') and not (
        path in {'/auth/me','/auth/workspace-access'} or path.startswith('/auth/invitations')):
        raise HTTPException(403,'Return to your own role for account or platform administration.')
    request.state.role_context={'actorId':actor.user_id,'role':claims['role'],'businessId':actor.tenant_id,'propertyId':claims.get('property')}
    return actor.model_copy(update={'role':claims['role'],'permissions':grants,'role_context_role':claims['role'],
        'role_context_actor_role':actor.role,'role_context_property_id':claims.get('property')})
