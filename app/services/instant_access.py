"""Atomic administrator-issued staff access; no invitation or email side effect."""
import re
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from app.core.permissions import PLATFORM_AUTHORITY_ROLES
from app.db.models import AgencyModel, ScopeMembershipModel, ScopeMembershipRoleModel, UserModel
from app.services.agency_accounts import change_agency_role
from app.repositories.platform import create_audit_event
from app.services.auth import hash_password, normalize_identity_email
from app.services.identity_access import AGENCY_MANAGERS, PLATFORM_ROLES
from app.services.invitation_management import invitation_roles
from app.services.temporary_passwords import generate_passphrase


class InstantAccessInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: str = Field(min_length=3, max_length=255)
    name: str = Field(default='', max_length=255)
    role: str = Field(min_length=1, max_length=120)
    password: SecretStr | None = None

    @field_validator('email')
    @classmethod
    def valid_email(cls, value):
        value = normalize_identity_email(value)
        if not re.fullmatch(r'[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+', value):
            raise ValueError('Enter a valid email address.')
        return value


def checked_password(value):
    password = value.get_secret_value() if value is not None else generate_passphrase()
    if len(password) < 12 or len(password.encode('utf-8')) > 72:
        raise HTTPException(422, 'Use a password of at least 12 characters and at most 72 UTF-8 bytes.')
    return password


def grant_instant(db, session, payload, *, tenant=None, agency=None):
    if not session.user_id or getattr(session, 'role_context_role', None):
        raise HTTPException(403, 'Use your own administrator account to grant access.')
    if tenant is not None:
        if payload.role not in {row['id'] for row in invitation_roles(db, session)['items']}:
            raise HTTPException(403, 'This role cannot be assigned in the selected business.')
    elif agency is not None:
        if session.role not in PLATFORM_AUTHORITY_ROLES or 'platform.users.manage' not in (session.permissions or []):
            raise HTTPException(403, 'Platform admin authority is required to assign agency accounts.')
        if payload.role not in {'agency_admin', 'agency_staff'}:
            raise HTTPException(403, 'Choose an agency role.')
    else:
        raise HTTPException(400, 'Choose an access scope.')
    email = normalize_identity_email(str(payload.email))
    try:
        if agency is not None:
            db.scalar(select(AgencyModel).where(AgencyModel.id == agency.id).with_for_update())
        # Lock the canonical identity, so grants to different businesses do not overwrite one another.
        user = db.scalar(select(UserModel).where(func.lower(func.trim(UserModel.email)) == email).with_for_update())
        created = user is None
        password = None
        if created:
            password = checked_password(payload.password)
            user = UserModel(email=email, name=payload.name.strip() or email.split('@')[0],
                hashed_password=hash_password(password), role=payload.role,
                tenant_id=str(tenant.id) if tenant else None, agency_id=str(agency.id) if agency else None)
            db.add(user); db.flush()
        elif tenant is not None and user.role in PLATFORM_ROLES | AGENCY_MANAGERS | {'agency_staff', 'customer', 'guest'}:
            raise HTTPException(409, 'This email belongs to a platform, agency or customer account. Manage that account in its own access section.')
        elif agency is not None and (user.agency_id != agency.id or user.tenant_id is not None or user.role not in AGENCY_MANAGERS | {'agency_staff'}):
            raise HTTPException(409, 'This email already belongs to another account scope. Its login and access have not changed.')

        changed = created
        if tenant is not None:
            member = db.scalar(select(ScopeMembershipModel).where(ScopeMembershipModel.user_id == user.id,
                ScopeMembershipModel.scope_type == 'tenant', ScopeMembershipModel.scope_id == str(tenant.id)).with_for_update())
            if member is None:
                member = ScopeMembershipModel(user_id=user.id, scope_type='tenant', scope_id=str(tenant.id))
                db.add(member); db.flush()
                # Retain a legacy primary role when adding a second role to that business.
                if not created and str(user.tenant_id) == str(tenant.id) and user.role != payload.role:
                    db.add(ScopeMembershipRoleModel(membership_id=member.id, role_name=user.role, assigned_by=session.user_id))
            if member.status != 'active':
                changed = True
            member.status = 'active'; member.revoked_at = None
            assigned = db.scalar(select(ScopeMembershipRoleModel).where(
                ScopeMembershipRoleModel.membership_id == member.id, ScopeMembershipRoleModel.role_name == payload.role))
            if assigned is None:
                assigned = ScopeMembershipRoleModel(membership_id=member.id, role_name=payload.role, assigned_by=session.user_id)
                db.add(assigned); changed = True
            elif assigned.status != 'active':
                changed = True
            assigned.status = 'active'; assigned.revoked_at = None
        elif not created and user.role != payload.role:
            # Explicit agency role selection changes only this single agency account.
            change_agency_role(db, session, user, payload.role); changed = True
        create_audit_event(db, tenant_id=str(tenant.id) if tenant else None,
            actor_user_id=session.user_id, action='auth.instant_access_granted', subject_type='user', subject_id=user.id,
            metadata_json={'scope': 'business' if tenant else 'agency', 'scopeId': str((tenant or agency).id),
                'role': payload.role, 'accountCreated': created, 'accessChanged': changed}, force=True)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, 'This account was updated at the same time. Retry to grant access without changing its password.') from exc
    except HTTPException:
        db.rollback(); raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(503, 'Access could not be saved. No account changes were committed.') from exc
    return {'success': True, 'accountCreated': created, 'alreadyHadAccess': not changed,
        'loginId': email, 'role': payload.role, 'scopeName': (tenant or agency).display_name if tenant else agency.name,
        **({'initialPassword': password} if created and payload.password is None else {})}
