"""Business staff access and platform-admin account security. Customers are excluded."""
from datetime import UTC, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session
from app.core.config import get_settings
from app.core.security import get_current_session
from app.core.permissions import get_membership_permissions, get_permissions_by_user
from app.db.models import AccountSessionModel, AccountSessionScopeModel, ScopeMembershipModel, ScopeMembershipRoleModel, UserModel, TenantModel
from app.db.session import get_db_session
from app.repositories.platform import create_audit_event
from app.services.account_sessions import aware, credential_revision, device_label, revoke_all
from app.services.auth import hash_password
from app.services.identity_access import AGENCY_MANAGERS, PLATFORM_OWNERS, authorize_staff_target
from app.services.invitation_management import managed_tenant as managed_business
from app.services.security_audit import request_context
from app.services.temporary_passwords import authorize_reset, can_reset, generate_passphrase, require_temporary_reset
from app.db.models import AccountPasswordChangeModel, AuditEventModel, AgencyBusinessAccessModel
from app.services.agency_business_access import available as shared_access_available, shared_role, SHARED_BUSINESS_ROLES
from app.services.instant_access import InstantAccessInput, grant_instant

router = APIRouter()
GLOBAL = PLATFORM_OWNERS | {'platform_admin', 'platform_staff'}


@router.post('/access/instant')
def instant_business_access(payload: 'InstantAccessInput', request: Request, response: Response,
        session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    if getattr(request.app.state, 'mobile_read_only', False):
        raise HTTPException(403, 'This connection is read-only.')
    response.headers['Cache-Control'] = 'private, no-store'
    return grant_instant(db, session, payload, tenant=managed_business(db, session))


def managed_tenant(db, session):
    if session.role == 'platform_staff' and 'platform.registry.read' in (session.permissions or []):
        tenant = db.get(TenantModel,session.tenant_id)
        if tenant:return tenant
    return managed_business(db,session)


def security_allowed(session):
    return session.role in PLATFORM_OWNERS or (session.role == 'platform_admin' and 'platform.users.manage' in (session.permissions or []))


def candidate_query(tenant):
    any_membership = exists(select(ScopeMembershipModel.id).where(ScopeMembershipModel.user_id == UserModel.id,
        ScopeMembershipModel.scope_type == 'tenant', ScopeMembershipModel.scope_id == str(tenant.id)))
    active_membership = exists(select(ScopeMembershipModel.id).join(ScopeMembershipRoleModel,
        ScopeMembershipRoleModel.membership_id == ScopeMembershipModel.id).where(ScopeMembershipModel.user_id == UserModel.id,
        ScopeMembershipModel.scope_type == 'tenant', ScopeMembershipModel.scope_id == str(tenant.id),
        ScopeMembershipModel.status.in_(['active', 'inactive']), ScopeMembershipRoleModel.status == 'active'))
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


def member_view(db, user, tenant, session, resolved_grant=None):
    source, roles = resolved_grant or grant(db, user, tenant)
    reset = can_reset(db, session, user)
    enabled = get_settings().account_session_tracking_enabled
    can_revoke = source in {'membership', 'primary'} and user.id != session.user_id
    if can_revoke:
        try:
            for role in roles: authorize_staff_target(db, session, role=role, tenant_id=str(tenant.id))
        except HTTPException:
            can_revoke = False
    is_active = True
    if source == 'membership':
        member_row = db.scalar(select(ScopeMembershipModel).where(
            ScopeMembershipModel.user_id == user.id,
            ScopeMembershipModel.scope_type == 'tenant',
            ScopeMembershipModel.scope_id == str(tenant.id),
        ))
        if member_row is not None and member_row.status != 'active':
            is_active = False
    return {'id': user.id, 'name': user.name or user.email, 'loginId': user.email,
        'roles': roles, 'scope': source, 'active': is_active, 'status': 'active' if is_active else 'inactive',
        'isOwner': bool(user.istenantowner and user.tenant_id == tenant.id),
        'canResetPassword': reset, 'canInspectSessions': enabled, 'canRevokeAccess': can_revoke, 'isSelf': user.id == session.user_id,
        'securityUnavailableReason': None if enabled else 'Login-device tracking and password reset require the account-security database update and activation.'}


def require_security_enabled():
    if not get_settings().account_session_tracking_enabled:
        raise HTTPException(503, 'Account security is not activated on this connection. Apply the session database update before enabling tracking and password reset.')


def target(db, session, user_id):
    tenant = managed_tenant(db, session)
    user = db.scalar(candidate_query(tenant).where(UserModel.id == user_id))
    if user is None: raise HTTPException(404, 'Staff account not found in this business.')
    return tenant, user


@router.get('/access')
def members(response: Response, search: str = Query('', max_length=100), offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100),
            session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    tenant = managed_tenant(db, session)
    # Inherited platform operators have their own Platform access directory.
    query = candidate_query(tenant).where(UserModel.role.not_in(GLOBAL))
    if search.strip():
        query = query.where(or_(UserModel.name.icontains(search.strip(), autoescape=True), UserModel.email.icontains(search.strip(), autoescape=True)))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(UserModel.email, UserModel.id).offset(offset).limit(limit)).all()
    user_ids = [user.id for user in rows]
    active = {}
    if get_settings().account_session_tracking_enabled and user_ids:
        active = {(uid, revision): (count, seen) for uid, revision, count, seen in db.execute(select(
            AccountSessionModel.user_id, AccountSessionModel.credential_revision, func.count(), func.max(AccountSessionScopeModel.last_seen_at)).join(
            AccountSessionScopeModel, AccountSessionScopeModel.session_id == AccountSessionModel.id).where(
            AccountSessionModel.user_id.in_(user_ids), AccountSessionScopeModel.tenant_id == str(tenant.id),
            AccountSessionScopeModel.revoked_at.is_(None), AccountSessionModel.revoked_at.is_(None), AccountSessionModel.expires_at > datetime.now(UTC)
        ).group_by(AccountSessionModel.user_id, AccountSessionModel.credential_revision)).all()}
    history = {}
    if get_settings().account_session_tracking_enabled and user_ids:
        history = {uid: (login, seen) for uid, login, seen in db.execute(select(
            AccountSessionModel.user_id, func.max(AccountSessionModel.created_at),
            func.max(AccountSessionScopeModel.last_seen_at)).join(AccountSessionScopeModel,
            AccountSessionScopeModel.session_id == AccountSessionModel.id).where(
            AccountSessionModel.user_id.in_(user_ids), AccountSessionScopeModel.tenant_id == str(tenant.id)
        ).group_by(AccountSessionModel.user_id)).all()}
    items = []
    for user in rows:
        source,roles = grant(db,user,tenant)
        view = member_view(db, user, tenant, session, (source, roles))
        count, seen = active.get((user.id, credential_revision(user.hashed_password, get_settings())), (0, None))
        login, historical_seen = history.get(user.id, (None, None))
        view.update(activeSessions=count if view['canInspectSessions'] else None,
            lastLoginAt=aware(login).isoformat() if login else None,
            lastAccessAt=aware(historical_seen).isoformat() if historical_seen else None)
        items.append(view)
    response.headers['Cache-Control'] = 'private, no-store'
    return {'items': items, 'total': total,
        'offset': offset, 'limit': limit, 'businessName': tenant.display_name}


@router.get('/access/{user_id}')
def access_detail(user_id: str, response: Response, session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    tenant, user = target(db, session, user_id)
    view = member_view(db, user, tenant, session)
    source, roles = grant(db, user, tenant)
    permissions = get_membership_permissions(db, roles, str(tenant.id)) if source in {'membership','agency_delegated'} else get_permissions_by_user(db, user)
    from app.services.access_control import business_permissions
    from app.core.hotel_staff import staff_permissions
    permissions = {p for role in roles for p in staff_permissions(role, permissions, tenant.vertical_packs)}
    view['permissions'] = business_permissions(db, tenant, permissions)
    view['businessId'] = str(tenant.id)
    view['businessName'] = tenant.display_name
    view['status'] = 'active'
    view['permissionAuthority'] = 'vertical+business-capabilities+business-role-grants'
    response.headers['Cache-Control'] = 'private, no-store'
    return view


@router.get('/access/{user_id}/sessions')
def sessions(user_id: str, response: Response, includeEnded: bool = False, session=Depends(get_current_session), db: Session=Depends(get_db_session), settings=Depends(get_settings)):
    require_security_enabled()
    tenant, user = target(db, session, user_id)
    now = datetime.now(UTC)
    revision = credential_revision(user.hashed_password, settings)
    query = select(AccountSessionModel, AccountSessionScopeModel.last_seen_at, AccountSessionScopeModel.revoked_at).join(AccountSessionScopeModel,
        AccountSessionScopeModel.session_id == AccountSessionModel.id).where(AccountSessionScopeModel.tenant_id == str(tenant.id),
        AccountSessionModel.user_id == user.id)
    if not includeEnded:
        query = query.where(AccountSessionScopeModel.revoked_at.is_(None), AccountSessionModel.revoked_at.is_(None),
            AccountSessionModel.expires_at > now, AccountSessionModel.credential_revision == revision)
    rows = db.execute(query.order_by(AccountSessionScopeModel.last_seen_at.desc()).limit(100)).all()
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    response.headers['Cache-Control'] = 'private, no-store'
    return {'items': [{'id': row.id, 'device': device_label(row.user_agent), 'platform': row.access_surface or 'Unknown',
        'ipAddress': row.ip_address, 'firstSeenAt': aware(row.created_at).isoformat(), 'lastSeenAt': aware(business_seen).isoformat(),
        'expiresAt': aware(row.expires_at).isoformat(), 'isCurrent': row.id == session.session_id,
        'status': 'ended' if row.revoked_at or scope_revoked or row.credential_revision != revision else 'expired' if aware(row.expires_at) <= now else 'active',
        'endedAt': aware(row.revoked_at or scope_revoked).isoformat() if row.revoked_at or scope_revoked else None
        } for row, business_seen, scope_revoked in rows], 'total': total}


@router.post('/access/{user_id}/revoke-access')
def revoke_business_access(user_id: str, request: Request, session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    if getattr(request.app.state, 'mobile_read_only', False): raise HTTPException(403, 'This connection is read-only.')
    tenant, user = target(db, session, user_id)
    view = member_view(db, user, tenant, session)
    if not view['canRevokeAccess']: raise HTTPException(403, 'This account cannot be revoked at your business access level.')
    # Preserve the canonical user. An explicit revoked membership also blocks
    # legacy primary-tenant fallback on the very next authenticated request.
    try:
        db.refresh(user, with_for_update=True)
        member = db.scalar(select(ScopeMembershipModel).where(ScopeMembershipModel.user_id == user.id,
            ScopeMembershipModel.scope_type == 'tenant', ScopeMembershipModel.scope_id == str(tenant.id)).with_for_update())
        if member is None:
            member = ScopeMembershipModel(user_id=user.id, scope_type='tenant', scope_id=str(tenant.id))
            db.add(member)
        member.status = 'revoked'; member.revoked_at = datetime.now(UTC)
        if member.id:
            for assigned in db.scalars(select(ScopeMembershipRoleModel).where(ScopeMembershipRoleModel.membership_id == member.id)).all():
                assigned.status = 'revoked'; assigned.revoked_at = datetime.now(UTC)
        create_audit_event(db, tenant_id=str(tenant.id), actor_user_id=session.user_id,
            action='auth.business_access_revoked', subject_type='user', subject_id=user.id,
            description='Business access revoked; other business memberships preserved.',
            metadata_json={'roles': view['roles']}, force=True, **request_context(request))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {'success': True}


class PasswordReset(BaseModel):
    model_config = ConfigDict(extra='forbid')
    password: SecretStr | None = None
    confirmLoginId: str = Field(min_length=3, max_length=255)

@router.post('/access/{user_id}/reset-password')
def reset_password(user_id: str, payload: PasswordReset, request: Request, response: Response,
                   session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    require_temporary_reset()
    if getattr(request.app.state, 'mobile_read_only', False): raise HTTPException(403, 'This connection is read-only.')
    tenant, user = target(db, session, user_id)
    return perform_password_reset(db, session, user, payload, request, response, str(tenant.id))


def perform_password_reset(db, session, user, payload, request, response, tenant_id=None):
    require_temporary_reset()
    if getattr(request.app.state, 'mobile_read_only', False): raise HTTPException(403, 'This connection is read-only.')
    authorize_reset(db, session, user)
    if payload.confirmLoginId.strip().lower() != user.email.lower(): raise HTTPException(409, 'The login ID changed. Refresh and confirm this account again.')
    password = payload.password.get_secret_value() if payload.password is not None else generate_passphrase()
    if len(password) < 12 or len(password.encode('utf-8')) > 72:
        raise HTTPException(422, 'Use a password of at least 12 characters and at most 72 UTF-8 bytes.')
    try:
        # Lock both identities in stable order, serializing actor rate limits and
        # target resets across workers without reciprocal-reset deadlocks.
        db.scalars(select(UserModel).where(UserModel.id.in_([user.id, session.user_id])).order_by(UserModel.id).with_for_update().execution_options(populate_existing=True)).all()
        actor = db.get(UserModel, session.user_id)
        if not actor or session.credential_revision != credential_revision(actor.hashed_password, get_settings()):
            raise HTTPException(401, 'Your login changed. Sign in again.')
        authorize_reset(db, session, user)
        if payload.confirmLoginId.strip().lower() != user.email.lower(): raise HTTPException(409, 'The login ID changed. Refresh and confirm this account again.')
        now = datetime.now(UTC)
        recent = select(AuditEventModel).where(AuditEventModel.action == 'auth.admin_password_reset')
        actor_count = db.scalar(select(func.count()).select_from(recent.where(AuditEventModel.actor_user_id == session.user_id, AuditEventModel.created_at > now - timedelta(hours=1)).subquery()))
        target_recent = db.scalar(recent.where(AuditEventModel.subject_id == user.id, AuditEventModel.created_at > now - timedelta(minutes=1)).limit(1))
        if actor_count >= 10 or target_recent:
            raise HTTPException(429, 'Too many password resets. Wait before trying again.')
        user.hashed_password = hash_password(password)
        revoke_all(db, user.id)
        expires_at = now + timedelta(hours=24)
        pending = db.get(AccountPasswordChangeModel, user.id)
        if pending is None:
            db.add(AccountPasswordChangeModel(user_id=user.id, expires_at=expires_at))
        else:
            pending.expires_at = expires_at
        create_audit_event(db, tenant_id=tenant_id, actor_user_id=session.user_id, actor_email=session.email,
            action='auth.admin_password_reset', subject_type='user', subject_id=user.id,
            description='Platform administrator reset account password and ended all prior sessions.',
            metadata_json={'sessionsRevoked': True}, status_code=200, force=True, **request_context(request))
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as error:
        db.rollback()
        raise HTTPException(503, 'The password reset could not be committed. No account changes were saved.') from error
    response.headers['Cache-Control'] = 'private, no-store'
    return {'success': True, 'sessionsRevoked': True, 'mustChangePassword': True,
        'expiresAt': expires_at.isoformat(), **({'temporaryPassword': password} if payload.password is None else {})}


@router.post('/access/{user_id}/sessions/{session_id}/revoke')
def revoke_session(user_id: str, session_id: str, request: Request, session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    require_security_enabled()
    if getattr(request.app.state, 'mobile_read_only', False): raise HTTPException(403, 'This connection is read-only.')
    tenant, user = target(db, session, user_id)
    view = member_view(db, user, tenant, session)
    if not view['canResetPassword'] and not view['canRevokeAccess']: raise HTTPException(403, 'This login is outside your management authority.')
    row = db.scalar(select(AccountSessionModel).where(AccountSessionModel.id == session_id, AccountSessionModel.user_id == user.id))
    if row is None: raise HTTPException(404, 'Login session not found.')
    scope = db.get(AccountSessionScopeModel, (row.id, str(tenant.id)))
    if scope is None: raise HTTPException(404, 'This login has not accessed the selected business.')
    if view['canResetPassword']:
        if row.revoked_at: return {'success': True}
        row.revoked_at = datetime.now(UTC)
    else:
        if scope.revoked_at: return {'success': True}
        scope.revoked_at = datetime.now(UTC)
    create_audit_event(db, tenant_id=str(tenant.id), actor_user_id=session.user_id, action='auth.session_revoked', subject_type='user',
        subject_id=user.id, metadata_json={'sessionId': row.id, 'scope': 'account' if view['canResetPassword'] else 'business'}, status_code=200, force=True, **request_context(request))
    db.commit()
    return {'success': True}
