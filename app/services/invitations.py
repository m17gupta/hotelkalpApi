from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import SessionContext, create_access_token
from app.db.models import (
    AgencyModel,
    RolesList,
    ScopeInvitationModel,
    ScopeMembershipModel,
    ScopeMembershipRoleModel,
    TenantModel,
    UserModel,
)
from app.repositories.platform import create_audit_event
from app.services.auth import hash_password, normalize_identity_email
from app.services.identity_access import (
    AGENCY_MANAGERS,
    PLATFORM_OWNERS,
    PLATFORM_ROLES,
    TENANT_MANAGERS,
    authorize_staff_target,
)
from app.services.invitation_mailer import (
    send_project_access_granted_email,
    send_user_invitation_email,
)


def _resolve_tenant(db: Session, identifier: str) -> TenantModel | None:
    return (
        db.get(TenantModel, identifier)
        or db.scalar(select(TenantModel).where(TenantModel.slug == identifier.strip().lower()))
    )


def invite_or_assign_user(
    db: Session,
    settings: Settings,
    session: SessionContext,
    *,
    email: str,
    role_name: str = "tenant_staff",
    tenant_ids: list[str] | None = None,
    agency_id: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    name: str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Invite a new user or grant project access to an existing user with strict delegated authority."""
    if not session.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to manage users.",
        )

    caller_role = (session.role or "").strip().lower()
    normalized_email = normalize_identity_email(email)
    role_name = (role_name or "tenant_staff").strip().lower()

    # Safety check: Cannot assign platform/superadmin roles via standard project invitation
    if role_name in PLATFORM_ROLES | AGENCY_MANAGERS | {'agency_staff', 'customer', 'guest', 'tenant_owner'}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Choose a business team role. Platform, agency, ownership and customer access use their own scope.",
        )

    # 1. Resolve and validate target tenants based on caller's delegated scope
    raw_tenant_ids = list(tenant_ids) if tenant_ids else []

    target_tenants: list[TenantModel] = []

    if caller_role in TENANT_MANAGERS:
        if not session.tenant_id or session.tenant_id == "platform_control":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tenant context is required to invite users.",
            )
        # Tenant admin can only invite to their OWN tenant
        own_tenant = _resolve_tenant(db, session.tenant_id)
        if not own_tenant:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found.")

        if raw_tenant_ids:
            for tid in raw_tenant_ids:
                resolved = _resolve_tenant(db, tid)
                if not resolved or str(resolved.id) != str(own_tenant.id):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Tenant administrators can only grant access to their own business.",
                    )
        target_tenants = [own_tenant]

    elif caller_role in AGENCY_MANAGERS | {"agency", "agency_staff"}:
        if not session.agency_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Agency context is required to invite users.",
            )
        if not raw_tenant_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please specify at least one business project to grant access.",
            )
        for tid in raw_tenant_ids:
            resolved = _resolve_tenant(db, tid)
            if not resolved:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tid}' not found.")
            if str(resolved.agency_id) != str(session.agency_id):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Business '{resolved.slug}' does not belong to your agency.",
                )
            target_tenants.append(resolved)

    elif caller_role in PLATFORM_OWNERS | {"super_admin", "platform_admin"}:
        if not raw_tenant_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please specify at least one business project to grant access.",
            )
        for tid in raw_tenant_ids:
            resolved = _resolve_tenant(db, tid)
            if not resolved:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tid}' not found.")
            target_tenants.append(resolved)
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to invite users.",
        )

    # Validate the actual delegated role for every target, including custom roles.
    from app.core.permissions import get_permissions_by_role
    from app.core.authz import ROLE_GRANTS
    role_record = db.scalar(select(RolesList).where(RolesList.role_name == role_name))
    if role_name not in ROLE_GRANTS and role_record is None:
        raise HTTPException(400, "Unknown staff role.")
    for tenant in target_tenants:
        authorize_staff_target(db, session, role=role_name, tenant_id=str(tenant.id))
        if role_record and role_record.tenant_id and str(role_record.tenant_id) != str(tenant.id):
            raise HTTPException(403, "Role belongs to a different business.")
        if caller_role not in PLATFORM_OWNERS | AGENCY_MANAGERS | {"platform_admin", "agency", "tenant_owner"}:
            from app.core.permissions import get_membership_permissions
            from app.core.hotel_staff import staff_permissions
            from app.services.access_control import business_permissions
            target_grants = set(business_permissions(db, tenant, staff_permissions(role_name, get_membership_permissions(db, [role_name], str(tenant.id)), tenant.vertical_packs)))
            if not target_grants.issubset(set(session.permissions or [])):
                raise HTTPException(403, "Cannot delegate permissions you do not hold.")

    # Inviter display name
    inviter = db.get(UserModel, session.user_id)
    inviter_name = (inviter.name if inviter and inviter.name else None) or session.email or "Workspace Administrator"
    business_names = [t.display_name or t.name or t.slug for t in target_tenants]

    # 2. Check if user already exists
    existing_user = db.scalar(
        select(UserModel).where(func.lower(func.trim(UserModel.email)) == normalized_email)
    )

    if existing_user:
        # User already exists -> Grant project memberships directly without recreating password
        changed = False
        for tenant in target_tenants:
            membership = db.scalar(
                select(ScopeMembershipModel).where(
                    ScopeMembershipModel.user_id == existing_user.id,
                    ScopeMembershipModel.scope_type == "tenant",
                    ScopeMembershipModel.scope_id == str(tenant.id),
                )
            )
            if membership is None:
                changed = True
                membership = ScopeMembershipModel(
                    user_id=existing_user.id,
                    scope_type="tenant",
                    scope_id=str(tenant.id),
                    status="active",
                    activated_at=datetime.now(tz=UTC),
                )
                db.add(membership)
                db.flush()

                # Assign role within scope membership
                db.add(
                    ScopeMembershipRoleModel(
                        membership_id=membership.id,
                        role_name=role_name,
                        status="active",
                        assigned_by=session.user_id,
                    )
                )
            else:
                changed = changed or membership.status != 'active' or membership.revoked_at is not None
                membership.status = "active"
                membership.revoked_at = None
                assigned = db.scalar(select(ScopeMembershipRoleModel).where(ScopeMembershipRoleModel.membership_id == membership.id, ScopeMembershipRoleModel.role_name == role_name))
                if assigned is None:
                    changed = True
                    db.add(ScopeMembershipRoleModel(membership_id=membership.id, role_name=role_name, status="active", assigned_by=session.user_id))
                else:
                    changed = changed or assigned.status != 'active' or assigned.revoked_at is not None
                    assigned.status = "active"
                    assigned.revoked_at = None

            # If user has no primary tenant assigned, bind this tenant
            if not existing_user.tenant_id and existing_user.role not in PLATFORM_ROLES | AGENCY_MANAGERS | {'agency_staff'}:
                existing_user.tenant_id = str(tenant.id)

        db.commit()

        if not changed:
            return {'status':'assigned','type':'existing_user','alreadyHadAccess':True,'email':normalized_email,
                    'userId':existing_user.id,'businessNames':business_names,'message':'This account already has the selected access.'}

        # Send notification email
        primary_tid = str(target_tenants[0].id) if target_tenants else None
        try:
            send_project_access_granted_email(
                db,
                settings,
                recipient_email=normalized_email,
                granter_name=inviter_name,
                business_names=business_names,
                tenant_id=primary_tid,
                base_url=origin,
            )
        except Exception:
            pass  # Do not block assignment if notification transport fails

        create_audit_event(
            db,
            tenant_id=primary_tid,
            actor_user_id=session.user_id,
            action="auth.project_access.granted",
            subject_type="user",
            subject_id=existing_user.id,
            description=f"Granted project access to {normalized_email} for {', '.join(business_names)}",
            metadata_json={"tenant_ids": [t.id for t in target_tenants], "role": role_name},
        )

        return {
            "status": "assigned",
            "type": "existing_user",
            "email": normalized_email,
            "userId": existing_user.id,
            "businessNames": business_names,
            "message": f"Project access granted to existing user {normalized_email}.",
        }

    # 3. New User -> Create ScopeInvitationModel and send invitation email
    raw_token = secrets.token_urlsafe(32)
    primary_token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    expires_at = datetime.now(tz=UTC) + timedelta(days=7)

    resolved_name = (
        name or " ".join(part for part in [first_name, last_name] if part).strip() or normalized_email.split("@")[0]
    )

    created_invitations: list[ScopeInvitationModel] = []
    for idx, tenant in enumerate(target_tenants):
        # The first invitation row uses primary_token_hash; subsequent rows get unique token hashes
        # so unique constraint on token_hash is strictly satisfied while primary raw_token unlocks all of them.
        row_token = raw_token if idx == 0 else f"{raw_token}:{tenant.id}"
        row_token_hash = primary_token_hash if idx == 0 else hashlib.sha256(row_token.encode()).hexdigest()

        # Check if an existing pending invitation exists for this email & tenant
        invitation = db.scalar(
            select(ScopeInvitationModel).where(
                func.lower(ScopeInvitationModel.email) == normalized_email,
                ScopeInvitationModel.scope_type == "tenant",
                ScopeInvitationModel.scope_id == str(tenant.id),
                ScopeInvitationModel.status == "pending",
            )
        )
        if invitation is None:
            invitation = ScopeInvitationModel(
                email=normalized_email,
                scope_type="tenant",
                scope_id=str(tenant.id),
                role_name=role_name,
                token_hash=row_token_hash,
                status="pending",
                delivery_status="pending",
                invited_by=session.user_id,
                expires_at=expires_at,
            )
            db.add(invitation)
        else:
            invitation.token_hash = row_token_hash
            invitation.role_name = role_name
            invitation.expires_at = expires_at
            invitation.invited_by = session.user_id
        created_invitations.append(invitation)

    db.commit()

    # Deliver invitation email
    primary_tid = str(target_tenants[0].id) if target_tenants else None
    email_sent = False
    try:
        email_sent = send_user_invitation_email(
            db,
            settings,
            recipient_email=normalized_email,
            inviter_name=inviter_name,
            business_names=business_names,
            token=raw_token,
            tenant_id=primary_tid,
            base_url=origin,
        )
    except Exception:
        pass

    for inv in created_invitations:
        inv.delivery_status = "delivered" if email_sent else "pending"
        inv.delivery_attempted_at = datetime.now(tz=UTC)
    db.commit()

    create_audit_event(
        db,
        tenant_id=primary_tid,
        actor_user_id=session.user_id,
        action="auth.invitation.sent",
        subject_type="invitation",
        subject_id=created_invitations[0].id if created_invitations else None,
        description=f"Sent project invitation to {normalized_email} for {', '.join(business_names)}",
        metadata_json={
            "tenant_ids": [t.id for t in target_tenants],
            "role": role_name,
            "delivered": email_sent,
        },
    )

    base_url = (origin or settings.public_web_url or "http://localhost:3000").rstrip("/")
    accept_url = f"{base_url}/accept-invitation?token={raw_token}"

    return {
        "status": "invited",
        "type": "new_user",
        "invitationId": created_invitations[0].id if created_invitations else None,
        "email": normalized_email,
        "businessNames": business_names,
        "emailSent": email_sent,
        "acceptUrl": accept_url,
        "message": f"Invitation sent to {normalized_email}.",
    }


def validate_invitation_token(db: Session, token: str) -> dict[str, Any]:
    """Validate token and return target businesses, inviter and recipient details."""
    if not token or len(token.strip()) < 10:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid invitation token.")

    token_hash = hashlib.sha256(token.strip().encode()).hexdigest()
    now = datetime.now(tz=UTC)

    primary = db.scalar(
        select(ScopeInvitationModel).where(
            ScopeInvitationModel.token_hash == token_hash,
            ScopeInvitationModel.status == "pending",
        )
    )

    if not primary:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invitation not found or has already been used.",
        )

    # Check expiration on primary
    exp = primary.expires_at
    if exp and exp.tzinfo is None:
        exp = exp.replace(tzinfo=UTC)
    if exp and exp < now:
        primary.status = "expired"
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This invitation link has expired. Please request a new invitation.",
        )

    invitations = _token_invitations(db, primary, token)

    tenant_ids = [inv.scope_id for inv in invitations if inv.scope_type == "tenant"]
    tenants = db.scalars(select(TenantModel).where(TenantModel.id.in_(tenant_ids))).all() if tenant_ids else []

    inviter = db.get(UserModel, primary.invited_by) if primary.invited_by else None
    inviter_name = (inviter.name if inviter and inviter.name else None) or "Workspace Administrator"

    return {
        "valid": True,
        "email": primary.email,
        "role": primary.role_name,
        "inviterName": inviter_name,
        "projects": [
            {
                "id": str(t.id),
                "name": t.display_name or t.name or t.slug,
                "slug": t.slug,
            }
            for t in tenants
        ],
    }


def accept_invitation(
    db: Session,
    settings: Settings,
    *,
    token: str,
    password: str,
    name: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
) -> tuple[UserModel, TenantModel, str]:
    """Accept invitation: set user password/name, activate memberships, return user, primary tenant and token."""
    validation = validate_invitation_token(db, token)
    email = validation["email"]
    now = datetime.now(tz=UTC)

    primary = db.scalar(select(ScopeInvitationModel).where(
        ScopeInvitationModel.token_hash == hashlib.sha256(token.strip().encode()).hexdigest()))
    invitations = _token_invitations(db, primary, token)

    if not invitations:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No invitations found.")

    if not password or len(password) < 6:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 6 characters long.",
        )

    # 1. Create or update user
    user = db.scalar(select(UserModel).where(func.lower(func.trim(UserModel.email)) == email))
    if user is not None:
        raise HTTPException(409, "Account already exists. Sign in and request access from the business owner.")
    # Compare-and-set consumes this exact pending batch in the same transaction as
    # account creation. Concurrent acceptance cannot reset a password or reuse it.
    claimed = db.execute(update(ScopeInvitationModel).where(
        ScopeInvitationModel.id.in_([inv.id for inv in invitations]),
        ScopeInvitationModel.status == "pending",
        ScopeInvitationModel.expires_at > now,
    ).values(status="accepting").execution_options(synchronize_session=False))
    if claimed.rowcount != len(invitations):
        db.rollback()
        raise HTTPException(409, "Invitation has expired or has already been used.")
    primary_tenant_id = invitations[0].scope_id if invitations[0].scope_type == "tenant" else None
    primary_tenant = db.get(TenantModel, primary_tenant_id) if primary_tenant_id else None

    resolved_name = (
        name or " ".join(part for part in [first_name, last_name] if part).strip() or email.split("@")[0]
    )

    if user is None:
        user = UserModel(
            email=email,
            hashed_password=hash_password(password),
            name=resolved_name,
            first_name=first_name or (resolved_name.split()[0] if resolved_name else None),
            last_name=last_name or (" ".join(resolved_name.split()[1:]) if resolved_name and len(resolved_name.split()) > 1 else None),
            role=invitations[0].role_name or "tenant_staff",
            tenant_id=primary_tenant_id,
        )
        db.add(user)
        db.flush()
    else:
        user.hashed_password = hash_password(password)
        if resolved_name:
            user.name = resolved_name
            if len(resolved_name.split()) > 1:
                user.first_name = resolved_name.split()[0]
                user.last_name = " ".join(resolved_name.split()[1:])
            else:
                user.first_name = resolved_name
        if not user.tenant_id and primary_tenant_id:
            user.tenant_id = primary_tenant_id
        db.flush()

    # 2. Activate ScopeMembershipModel for each invited tenant
    for inv in invitations:
        inv.status = "accepted"
        inv.accepted_by = user.id
        inv.accepted_at = now

        if inv.scope_type == "tenant":
            membership = db.scalar(
                select(ScopeMembershipModel).where(
                    ScopeMembershipModel.user_id == user.id,
                    ScopeMembershipModel.scope_type == "tenant",
                    ScopeMembershipModel.scope_id == inv.scope_id,
                )
            )
            if membership is None:
                membership = ScopeMembershipModel(
                    user_id=user.id,
                    scope_type="tenant",
                    scope_id=inv.scope_id,
                    status="active",
                    activated_at=now,
                )
                db.add(membership)
                db.flush()

                db.add(
                    ScopeMembershipRoleModel(
                        membership_id=membership.id,
                        role_name=inv.role_name,
                        status="active",
                        assigned_by=inv.invited_by or user.id,
                    )
                )
            else:
                membership.status = "active"
                membership.revoked_at = None
                assigned = db.scalar(select(ScopeMembershipRoleModel).where(ScopeMembershipRoleModel.membership_id == membership.id, ScopeMembershipRoleModel.role_name == inv.role_name))
                if assigned is None:
                    db.add(ScopeMembershipRoleModel(membership_id=membership.id, role_name=inv.role_name, status="active", assigned_by=inv.invited_by or user.id))
                else:
                    assigned.status = "active"
                    assigned.revoked_at = None

    db.commit()
    db.refresh(user)

    # 3. Create access token
    # Permissions are resolved from the database on every request (see get_current_session),
    # so they are not embedded in the token. Embedding ~200 permissions makes the JWT ~5KB, and the
    # resulting Set-Cookie header exceeds nginx's proxy_buffer_size, producing a 502 Bad Gateway.
    access_token = create_access_token(
        id=user.id,
        email=user.email,
        tenant_id=primary_tenant_id,
        agency_id=user.agency_id,
        role=user.role,
        settings=settings, password_hash=user.hashed_password,
    )

    create_audit_event(
        db,
        tenant_id=primary_tenant_id,
        actor_user_id=user.id,
        action="auth.invitation.accepted",
        subject_type="user",
        subject_id=user.id,
        description=f"User {user.email} accepted invitation and activated project access.",
    )

    return user, primary_tenant, access_token


def _token_invitations(db: Session, primary: ScopeInvitationModel, token: str) -> list[ScopeInvitationModel]:
    """Only rows cryptographically bound to this link; never group by email alone."""
    now = datetime.now(tz=UTC)
    candidates = db.scalars(select(ScopeInvitationModel).where(
        ScopeInvitationModel.email == primary.email,
        ScopeInvitationModel.status == "pending",
        ScopeInvitationModel.expires_at > now,
    )).all()
    selected = [row for row in candidates if row.id == primary.id or
                row.token_hash == hashlib.sha256(f"{token.strip()}:{row.scope_id}".encode()).hexdigest()]
    return sorted(selected, key=lambda row: row.id != primary.id)


def get_user_accessible_workspaces(db: Session, user: UserModel) -> list[dict[str, Any]]:
    """Return all projects/tenants the user is authorized to access."""
    role = (user.role or "").lower()
    workspaces: dict[str, dict[str, Any]] = {}

    # Case 1: Platform-wide access
    if role in PLATFORM_ROLES | {"platform_owner", "platform_admin", "super_admin"}:
        tenants = db.scalars(select(TenantModel).order_by(TenantModel.created_at.desc())).all()
        for t in tenants:
            workspaces[str(t.id)] = {
                "id": str(t.id),
                "name": t.display_name or t.slug,
                "slug": t.slug,
                "role": role,
                "isPrimary": str(t.id) == str(user.tenant_id),
                "scopeType": "platform",
                "vertical": t.vertical_packs, "businessType": t.business_type,
            }
        return list(workspaces.values())

    # Case 2: Agency-wide access
    if role in AGENCY_MANAGERS:
        if user.agency_id:
            tenants = db.scalars(
                select(TenantModel).where(TenantModel.agency_id == user.agency_id).order_by(TenantModel.display_name)
            ).all()
            for t in tenants:
                workspaces[str(t.id)] = {
                    "id": str(t.id),
                    "name": t.display_name or t.slug,
                    "slug": t.slug,
                    "role": role,
                    "isPrimary": str(t.id) == str(user.tenant_id),
                    "scopeType": "agency",
                    "vertical": t.vertical_packs, "businessType": t.business_type,
                }

    # Case 3: Scope Memberships (explicit project grants)
    if role in AGENCY_MANAGERS and user.agency_id:
        from app.services.agency_business_access import shared_businesses
        shared_links = list(shared_businesses(db, user.agency_id))
        missing_shared_ids = [str(link.tenant_id) for link in shared_links if str(link.tenant_id) not in workspaces]
        shared_tenants = (
            {
                str(t.id): t
                for t in db.scalars(select(TenantModel).where(TenantModel.id.in_(missing_shared_ids))).all()
            }
            if missing_shared_ids
            else {}
        )
        for link in shared_links:
            tenant = shared_tenants.get(str(link.tenant_id))
            if tenant and str(tenant.id) not in workspaces:
                workspaces[str(tenant.id)] = {'id': str(tenant.id), 'name': tenant.display_name or tenant.slug,
                    'slug': tenant.slug, 'role': link.role_name, 'isPrimary': False, 'scopeType': 'agency_delegated',
                    'vertical': tenant.vertical_packs, 'businessType': tenant.business_type}

    # Explicit individual business roles remain independent of agency association.
    memberships = db.scalars(
        select(ScopeMembershipModel).where(
            ScopeMembershipModel.user_id == user.id,
            ScopeMembershipModel.scope_type == "tenant",
            ScopeMembershipModel.status == "active",
        )
    ).all()

    candidate_memberships = [m for m in memberships if str(m.scope_id) not in workspaces]
    if candidate_memberships:
        tenant_ids = list({str(m.scope_id) for m in candidate_memberships})
        membership_ids = [m.id for m in candidate_memberships]
        tenants_by_id = {
            str(t.id): t
            for t in db.scalars(select(TenantModel).where(TenantModel.id.in_(tenant_ids))).all()
        }
        roles_by_membership: dict[Any, str] = {}
        for m_id, role_name in db.execute(
            select(ScopeMembershipRoleModel.membership_id, ScopeMembershipRoleModel.role_name).where(
                ScopeMembershipRoleModel.membership_id.in_(membership_ids),
                ScopeMembershipRoleModel.status == "active",
            )
        ).all():
            roles_by_membership.setdefault(m_id, role_name)

        for m in candidate_memberships:
            tenant = tenants_by_id.get(str(m.scope_id))
            if tenant and str(tenant.id) not in workspaces:
                membership_role = roles_by_membership.get(m.id)
                workspaces[str(tenant.id)] = {
                    "id": str(tenant.id),
                    "name": tenant.display_name or tenant.slug,
                    "slug": tenant.slug,
                    "role": membership_role or user.role or "tenant_staff",
                    "isPrimary": str(tenant.id) == str(user.tenant_id),
                    "scopeType": "membership",
                    "vertical": tenant.vertical_packs, "businessType": tenant.business_type,
                }

    # Case 4: Primary tenant on user record
    if user.tenant_id and str(user.tenant_id) not in workspaces:
        explicit_membership = db.scalar(select(ScopeMembershipModel).where(
            ScopeMembershipModel.user_id == user.id, ScopeMembershipModel.scope_type == "tenant",
            ScopeMembershipModel.scope_id == str(user.tenant_id)))
        if explicit_membership is not None:
            return list(workspaces.values())
        tenant = db.get(TenantModel, user.tenant_id)
        if tenant:
            workspaces[str(tenant.id)] = {
                "id": str(tenant.id),
                "name": tenant.display_name or tenant.slug,
                "slug": tenant.slug,
                "role": user.role,
                "isPrimary": True,
                "scopeType": "primary",
                "vertical": tenant.vertical_packs, "businessType": tenant.business_type,
            }

    return list(workspaces.values())
