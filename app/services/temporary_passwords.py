"""Scoped temporary credentials built on canonical users, memberships and sessions."""
from datetime import UTC, datetime
from functools import lru_cache
import hashlib
from pathlib import Path
import secrets
from fastapi import HTTPException
from sqlalchemy import select
from app.core.config import get_settings
from app.db.models import (AccountPasswordChangeModel, PermissionsList, RolePermissionsList,
    RolesList, ScopeMembershipModel, ScopeMembershipRoleModel, TenantModel)
from app.services.identity_access import PLATFORM_ROLES, authorize_staff_target

RESET_PERMISSION = 'platform.users.reset_password'


@lru_cache(maxsize=1)
def wordlist():
    raw = (Path(__file__).parents[1] / 'data' / 'eff_large_wordlist.txt').read_bytes().replace(b'\r\n', b'\n')
    if hashlib.sha256(raw).hexdigest() != 'addd35536511597a02fa0a9ff1e5284677b8883b83e986e43f15a3db996b903e':
        raise RuntimeError('Passphrase dictionary integrity check failed.')
    # Exclude four hyphenated entries so every result has exactly six words.
    # All remaining 7,772 vetted words have the same selection probability.
    words = tuple(line.split()[1] for line in raw.decode('ascii').splitlines() if line.split()[1].isalpha())
    if len(set(words)) != 7772 or any(not w.isalpha() or len(w) > 11 for w in words):
        raise RuntimeError('Passphrase dictionary format is invalid.')
    return words


def generate_passphrase():
    # Independent uniform CSPRNG draws, including repeats: about 77.5 bits.
    # Six words of at most 11 ASCII characters plus five hyphens fit bcrypt.
    return '-'.join(secrets.choice(wordlist()).upper() for _ in range(6))


def pending_change(db, user_id):
    if not get_settings().temporary_password_reset_enabled:
        return None
    return db.get(AccountPasswordChangeModel, user_id)


def require_temporary_reset():
    settings = get_settings()
    if not settings.account_session_tracking_enabled or not settings.temporary_password_reset_enabled:
        raise HTTPException(503, 'Temporary password reset needs its account-security database update and activation.')


def delegated_scopes(db, user_id):
    """Only fresh, explicit active scoped grants, never a built-in role fallback."""
    rows = db.execute(select(ScopeMembershipModel.scope_type, ScopeMembershipModel.scope_id,
        RolesList.tenant_id, RolesList.agency_id).join(ScopeMembershipRoleModel,
        ScopeMembershipRoleModel.membership_id == ScopeMembershipModel.id).join(RolesList,
        RolesList.role_name == ScopeMembershipRoleModel.role_name).join(RolePermissionsList,
        RolePermissionsList.role_id == RolesList.id).join(PermissionsList,
        PermissionsList.id == RolePermissionsList.permission_id).where(
        ScopeMembershipModel.user_id == user_id, ScopeMembershipModel.status == 'active',
        ScopeMembershipRoleModel.status == 'active', RolePermissionsList.status == 'active',
        PermissionsList.permission_name == RESET_PERMISSION)).all()
    scopes = set()
    for kind, scope_id, tenant_id, agency_id in rows:
        if kind == 'tenant' and not agency_id and (not tenant_id or str(tenant_id) == str(scope_id)):
            scopes.add((kind, str(scope_id)))
        if kind == 'agency' and not tenant_id and (not agency_id or str(agency_id) == str(scope_id)):
            scopes.add((kind, str(scope_id)))
    return scopes


def authorize_reset(db, session, user):
    if not session.user_id or user.id == session.user_id or user.role == 'customer':
        raise HTTPException(403, 'This account cannot be reset from staff access.')
    if session.role in {'super_admin', 'platform_owner', 'platform_admin'}:
        if 'platform.users.manage' not in (session.permissions or []) and session.role != 'super_admin':
            raise HTTPException(403, 'Platform account management access is required.')
        authorize_staff_target(db, session, role=user.role, tenant_id=user.tenant_id, agency_id=user.agency_id)
        return
    if session.role != 'platform_staff' or user.role in PLATFORM_ROLES:
        raise HTTPException(403, 'Password reset is outside your delegated authority.')
    scopes = delegated_scopes(db, session.user_id)
    tenants = set(db.scalars(select(ScopeMembershipModel.scope_id).where(
        ScopeMembershipModel.user_id == user.id, ScopeMembershipModel.scope_type == 'tenant',
        ScopeMembershipModel.status == 'active')).all())
    if user.tenant_id:
        tenants.add(str(user.tenant_id))
    # A global credential affects all memberships. Require every affected scope,
    # not merely the currently selected business, including agency-wide access.
    if user.agency_id and ('agency', str(user.agency_id)) not in scopes:
        raise HTTPException(403, 'The account also has agency access outside your reset scope.')
    if not tenants and not user.agency_id:
        raise HTTPException(403, 'The account has no delegated reset scope.')
    for tenant_id in tenants:
        tenant = db.get(TenantModel, tenant_id)
        if ('tenant', str(tenant_id)) not in scopes and not (tenant and ('agency', str(tenant.agency_id)) in scopes):
            raise HTTPException(403, 'The account has business access outside your reset scope.')


def can_reset(db, session, user):
    try:
        require_temporary_reset()
        authorize_reset(db, session, user)
        return True
    except HTTPException:
        return False
