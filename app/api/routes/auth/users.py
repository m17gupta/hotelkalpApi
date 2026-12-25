from fastapi import APIRouter, Body, Depends, HTTPException, Response, status
from typing import Any
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.security import SessionContext, get_current_session
from app.db.models import TenantModel, UserModel
from app.db.session import get_db_session
from app.schemas.requests import UpdateProfileRequest
from app.schemas.responses import SessionResponse
from app.services.auth import get_user_permissions, update_user
from app.services.identity_access import authorize_staff_target
from app.repositories.platform import create_audit_event
from app.services.security_audit import record_security_event
from fastapi import Request

router = APIRouter(tags=["auth - Users"])


@router.post("/users", summary="Create or invite a new user")
def create_or_invite_user(
    request: Request,
    payload: dict[str, Any] = Body(...),
    session: SessionContext = Depends(require_permission("users.read")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.invitations import invite_or_assign_user
    email = payload.get("email")
    if not email:
        raise HTTPException(status_code=400, detail="Email is required.")
    
    tenant_id = payload.get("tenant_id")
    tenant_ids = [tenant_id] if tenant_id else []
    if not tenant_ids and session.tenant_id and session.tenant_id != "platform_control":
        tenant_ids = [session.tenant_id]

    origin = (
        payload.get("origin")
        or request.headers.get("origin")
        or (request.headers.get("referer", "").split("/canvas")[0] if "/canvas" in request.headers.get("referer", "") else None)
    )

    res = invite_or_assign_user(
        db,
        settings,
        session,
        email=email,
        role_name=payload.get("role", "tenant_staff"),
        tenant_ids=tenant_ids,
        agency_id=payload.get("agency_id"),
        name=payload.get("name"),
        origin=origin,
    )
    return {"success": True, "data": res, "message": "User invited successfully."}



def _resolve_tenant_slug(db: Session, tenant_id: str | None) -> str:
    if tenant_id is None:
        return "platform_control"
    tenant = db.get(TenantModel, tenant_id)
    return str(tenant.slug) if tenant else str(tenant_id)


def _serialize_user_session(
    db: Session, user: UserModel, tenant_id: str | None = None,
    permissions: list[str] | None = None,
) -> SessionResponse:
    target_tenant_id = tenant_id or user.tenant_id
    from app.services.temporary_passwords import pending_change
    base = {
        "id": user.id,
        "mustChangePassword": bool(pending_change(db, user.id)),
        "email": user.email,
        "role": user.role,
        "name": user.name,
        "tenant_id": _resolve_tenant_slug(db, target_tenant_id),
        "agency_id": str(user.agency_id) if user.agency_id else None,
        "isTenantOwner": user.istenantowner,
    }

    role = (user.role or "").lower()
    if role == "customer":
        base.update({
            "first_name": user.first_name,
            "last_name": user.last_name,
            "addresses": user.addresses,
            "wishlist": user.wishlist,
        })

    if permissions is not None:
        base["permissions"] = permissions

    return SessionResponse(**base)


@router.patch("/update-profile", summary="Update the current user's profile")
def update_profile(
    payload: UpdateProfileRequest,
    response: Response,
    request: Request,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    session: SessionContext = Depends(get_current_session),
):
    if not session.user_id:
        raise HTTPException(401, "Authentication required.")
    subject_id = payload.id or session.user_id
    subject = db.get(UserModel, subject_id)
    if subject is None:
        raise HTTPException(404, "User not found.")
    if str(subject.id) != str(session.user_id):
        authorize_staff_target(db, session, role=subject.role, tenant_id=subject.tenant_id, agency_id=subject.agency_id)
    payload = payload.model_copy(update={"id": subject.id})
    changes: dict = {}
    user = update_user(db, payload, changes)

    self_change = str(user.id) == str(session.user_id)
    base_meta = {"self_change": self_change, "subject_email": user.email, "via": "update-profile"}
    common = dict(
        actor_user_id=session.user_id, actor_email=session.email,
        subject_id=str(user.id), tenant_id=user.tenant_id,
        status_code=200,
    )
    if changes.get("password_changed"):
        record_security_event(
            db, request, action="auth.password_changed",
            description=f"Password changed for {user.email} by {session.email}",
            metadata={**base_meta, "password_changed": True}, **common,
        )
    if changes.get("email_changed"):
        record_security_event(
            db, request, action="auth.email_changed",
            description=f"Email changed from {changes.get('old_email')} to {changes.get('new_email')}",
            metadata={**base_meta, "old_email": changes.get("old_email"), "new_email": changes.get("new_email")},
            **common,
        )
    other_fields = [f for f in changes.get("changed_fields", []) if f not in ("password", "email")]
    if other_fields or not (changes.get("password_changed") or changes.get("email_changed")):
        record_security_event(
            db, request, action="auth.profile_updated",
            description=f"Profile updated for {user.email} by {session.email}",
            metadata={**base_meta, "changed_fields": other_fields}, **common,
        )
    db.commit()
    permissions = get_user_permissions(db, user.id, tenant_id=user.tenant_id, agency_id=user.agency_id)
    session_payload = _serialize_user_session(db, user, permissions=permissions)
    return {"user": session_payload, "message": "Profile updated successfully."}


@router.get("/users", summary="List users by role and tenant scope")
def get_all_users(
    session: SessionContext = Depends(require_permission("users.read")),
    db: Session = Depends(get_db_session),
    selectTenant: str | None = None,
    selectAgency: str | None = None,
    role: str | None = None,
    search: str | None = None,
):
    if session.user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")

    from datetime import UTC, datetime
    from app.db.models import (
        AgencyModel,
        ScopeInvitationModel,
        ScopeMembershipModel,
        ScopeMembershipRoleModel,
    )
    from app.services.agency_business_access import shared_role

    def _resolve_tenant_id(identifier: str) -> str:
        t = db.get(TenantModel, identifier) or db.scalar(select(TenantModel).where(TenantModel.slug == identifier))
        return str(t.id) if t else identifier

    def _serialize_user(user: UserModel, *, effective_role: str | None = None, status_val: str = "active") -> dict[str, Any]:
        return {
            "id": user.id,
            "email": user.email,
            "name": user.name,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "tenant_id": user.tenant_id,
            "agency_id": user.agency_id,
            "is_tenant_owner": user.istenantowner,
            "role": effective_role or user.role,
            "status": status_val,
            "createdAt": user.created_at.isoformat() if user.created_at else None,
            "addresses": user.addresses,
        }

    # Determine if we are listing for a specific tenant scope
    target_tenant_id: str | None = None
    if session.role in ("platform_admin", "platform_owner", "super_admin", "platform_staff"):
        if selectTenant and selectTenant != "platform_control":
            target_tenant_id = _resolve_tenant_id(selectTenant)
    elif session.role in ("agency", "agency_admin", "agency_owner", "agency_staff"):
        if selectTenant and selectTenant != "platform_control":
            target_tenant_id = _resolve_tenant_id(selectTenant)
            tenant_obj = db.get(TenantModel, target_tenant_id)
            if tenant_obj and str(tenant_obj.agency_id or "") != str(session.agency_id or ""):
                if not (session.agency_id and shared_role(db, session.agency_id, str(tenant_obj.id))):
                    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Selected business is outside the agency scope.")
    elif session.role in ("tenant_admin", "tenant_staff", "staff"):
        target_tenant_id = session.tenant_id

    if target_tenant_id and target_tenant_id != "platform_control":
        by_email: dict[str, dict[str, Any]] = {}

        # 1. Direct primary-tenant users (non-customer)
        direct_users = db.scalars(
            select(UserModel)
            .where(UserModel.role != "customer", UserModel.tenant_id == target_tenant_id)
            .order_by(UserModel.created_at.desc())
        ).all()
        for u in direct_users:
            key = (u.email or "").strip().lower()
            if key:
                by_email[key] = _serialize_user(u)

        # 2. Active ScopeMembershipModel members for this tenant (multi-business invites, upgraded customers, etc.)
        memberships = db.scalars(
            select(ScopeMembershipModel).where(
                ScopeMembershipModel.scope_type == "tenant",
                ScopeMembershipModel.scope_id == target_tenant_id,
                ScopeMembershipModel.status == "active",
            )
        ).all()
        for m in memberships:
            u = db.get(UserModel, m.user_id)
            if not u:
                continue
            scoped_role = db.scalar(
                select(ScopeMembershipRoleModel.role_name).where(
                    ScopeMembershipRoleModel.membership_id == m.id,
                    ScopeMembershipRoleModel.status == "active",
                )
            )
            key = (u.email or "").strip().lower()
            if key:
                by_email[key] = _serialize_user(u, effective_role=scoped_role or u.role)

        # 3. Pending invitations for this tenant
        now = datetime.now(tz=UTC)
        pending_invites = db.scalars(
            select(ScopeInvitationModel)
            .where(
                ScopeInvitationModel.scope_type == "tenant",
                ScopeInvitationModel.scope_id == target_tenant_id,
                ScopeInvitationModel.status == "pending",
            )
            .order_by(ScopeInvitationModel.created_at.desc())
        ).all()
        for inv in pending_invites:
            exp = inv.expires_at
            if exp and exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
            if exp and exp < now:
                continue
            key = (inv.email or "").strip().lower()
            if key and key not in by_email:
                by_email[key] = {
                    "id": f"inv_{inv.id}",
                    "email": inv.email,
                    "name": inv.email.split("@")[0] if inv.email else "Invited User",
                    "first_name": None,
                    "last_name": None,
                    "tenant_id": target_tenant_id,
                    "agency_id": None,
                    "is_tenant_owner": False,
                    "role": inv.role_name or "tenant_staff",
                    "status": "invited",
                    "createdAt": inv.created_at.isoformat() if inv.created_at else None,
                    "addresses": None,
                }

        items = list(by_email.values())
        if role:
            items = [u for u in items if (u.get("role") or "").lower() == role.lower()]
        if search:
            s = search.strip().lower()
            items = [
                u for u in items
                if s in (u.get("name") or "").lower()
                or s in (u.get("email") or "").lower()
                or s in (u.get("first_name") or "").lower()
                or s in (u.get("last_name") or "").lower()
            ]
        return {"data": items, "success": True, "total": len(items)}

    # Non-tenant-scoped fallback (platform or agency-wide)
    query = select(UserModel).where(UserModel.role != "customer")

    if session.role in ("platform_admin", "platform_owner", "super_admin", "platform_staff"):
        if selectAgency:
            agency = db.get(AgencyModel, selectAgency) or db.scalar(select(AgencyModel).where(AgencyModel.slug == selectAgency))
            target_agency_id = agency.id if agency else selectAgency
            query = query.where(UserModel.agency_id == target_agency_id)
        else:
            query = query.where(
                (UserModel.role.like("platform_%")) |
                (UserModel.role == "super_admin") |
                ((UserModel.tenant_id.is_(None)) & (UserModel.agency_id.is_(None)))
            )
    elif session.role in ("agency", "agency_admin", "agency_owner", "agency_staff"):
        query = query.where(UserModel.agency_id == session.agency_id)
    else:
        query = query.where(UserModel.id == session.user_id)

    if role:
        query = query.where(UserModel.role == role)

    if search:
        s = f"%{search.strip()}%"
        query = query.where(
            (UserModel.name.ilike(s)) |
            (UserModel.email.ilike(s)) |
            (UserModel.first_name.ilike(s)) |
            (UserModel.last_name.ilike(s))
        )

    users = db.scalars(query.order_by(UserModel.created_at.desc())).all()

    return {
        "data": [_serialize_user(user) for user in users],
        "success": True,
        "total": len(users),
    }


def _resolve_target_tenant_id(db: Session, session: SessionContext, tenant_id: str | None) -> str | None:
    raw = tenant_id or session.tenant_id
    if not raw or raw == "platform_control":
        return None
    t = db.get(TenantModel, raw) or db.scalar(select(TenantModel).where(TenantModel.slug == raw))
    return str(t.id) if t else raw


@router.patch("/users/{user_id}", summary="Update a team member's name or role within the current business")
def update_tenant_user(
    user_id: str,
    payload: dict[str, Any] = Body(...),
    tenant_id: str | None = None,
    session: SessionContext = Depends(require_permission("users.read")),
    db: Session = Depends(get_db_session),
):
    if session.user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")

    from app.db.models import ScopeInvitationModel, ScopeMembershipModel, ScopeMembershipRoleModel

    target_tenant_id = _resolve_target_tenant_id(db, session, tenant_id or payload.get("tenant_id"))
    new_role = str(payload.get("role") or "").strip().lower() or None
    new_name = str(payload.get("name") or "").strip() or None
    raw_active = payload.get("active")
    raw_status = str(payload.get("status") or "").strip().lower()
    desired_active: bool | None = None
    if isinstance(raw_active, bool):
        desired_active = raw_active
    elif raw_status in {"active", "inactive"}:
        desired_active = raw_status == "active"

    if user_id.startswith("inv_"):
        inv_id = user_id[4:]
        inv = db.get(ScopeInvitationModel, inv_id)
        if not inv or (target_tenant_id and str(inv.scope_id) != target_tenant_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found.")
        if new_role:
            authorize_staff_target(db, session, role=new_role, tenant_id=str(inv.scope_id))
            inv.role_name = new_role
        db.commit()
        return {"success": True, "id": user_id, "role": inv.role_name, "message": "Invitation updated."}

    user = db.get(UserModel, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    role_to_check = new_role or user.role
    authorize_staff_target(db, session, role=role_to_check, tenant_id=target_tenant_id or user.tenant_id, agency_id=user.agency_id)

    if new_name:
        user.name = new_name
        parts = new_name.split()
        user.first_name = parts[0] if parts else None
        user.last_name = " ".join(parts[1:]) if len(parts) > 1 else None

    if new_role:
        if target_tenant_id:
            membership = db.scalar(
                select(ScopeMembershipModel).where(
                    ScopeMembershipModel.user_id == user.id,
                    ScopeMembershipModel.scope_type == "tenant",
                    ScopeMembershipModel.scope_id == target_tenant_id,
                )
            )
            if membership is not None:
                membership.status = "active"
                membership.revoked_at = None
                existing_roles = db.scalars(
                    select(ScopeMembershipRoleModel).where(ScopeMembershipRoleModel.membership_id == membership.id)
                ).all()
                matched = False
                for r in existing_roles:
                    if r.role_name == new_role:
                        r.status = "active"
                        r.revoked_at = None
                        matched = True
                    else:
                        r.status = "revoked"
                if not matched:
                    db.add(ScopeMembershipRoleModel(
                        membership_id=membership.id,
                        role_name=new_role,
                        status="active",
                        assigned_by=session.user_id,
                    ))
            if str(user.tenant_id or "") == target_tenant_id:
                user.role = new_role
        else:
            user.role = new_role

    if desired_active is not None and target_tenant_id:
        membership = db.scalar(
            select(ScopeMembershipModel).where(
                ScopeMembershipModel.user_id == user.id,
                ScopeMembershipModel.scope_type == "tenant",
                ScopeMembershipModel.scope_id == target_tenant_id,
            )
        )
        if membership is None:
            membership = ScopeMembershipModel(
                user_id=user.id,
                scope_type="tenant",
                scope_id=target_tenant_id,
                status="active" if desired_active else "inactive",
            )
            db.add(membership)
            db.flush()
            db.add(ScopeMembershipRoleModel(
                membership_id=membership.id,
                role_name=new_role or user.role,
                status="active",
                assigned_by=session.user_id,
            ))
        else:
            membership.status = "active" if desired_active else "inactive"
            membership.revoked_at = None if desired_active else __import__("datetime").datetime.now(__import__("datetime").UTC)
        if not desired_active:
            try:
                from app.services.account_sessions import revoke_all
                revoke_all(db, user.id)
            except Exception:
                pass

    db.commit()
    return {
        "success": True,
        "id": user.id,
        "name": user.name,
        "role": new_role or user.role,
        **({"active": desired_active, "status": "active" if desired_active else "inactive"} if desired_active is not None else {}),
        "message": "User updated.",
    }


@router.delete("/users/{user_id}", summary="Remove a user's access from the current business without deleting shared accounts")
def remove_tenant_user(
    user_id: str,
    tenant_id: str | None = None,
    session: SessionContext = Depends(require_permission("users.read")),
    db: Session = Depends(get_db_session),
):
    if session.user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")

    from datetime import UTC, datetime
    from app.db.models import ScopeInvitationModel, ScopeMembershipModel, ScopeMembershipRoleModel

    target_tenant_id = _resolve_target_tenant_id(db, session, tenant_id)
    if not target_tenant_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Business context is required to remove a member.")

    now = datetime.now(tz=UTC)

    if user_id.startswith("inv_"):
        inv_id = user_id[4:]
        inv = db.get(ScopeInvitationModel, inv_id)
        if not inv or str(inv.scope_id) != target_tenant_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found.")
        authorize_staff_target(db, session, role=inv.role_name or "tenant_staff", tenant_id=target_tenant_id)
        inv.status = "revoked"
        db.commit()
        return {"success": True, "removedFromTenant": target_tenant_id, "accountRetained": False, "message": "Invitation revoked."}

    user = db.get(UserModel, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    if str(user.id) == str(session.user_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot remove your own account.")

    authorize_staff_target(db, session, role=user.role, tenant_id=target_tenant_id, agency_id=user.agency_id)

    # 1. Revoke membership for this specific business only
    membership = db.scalar(
        select(ScopeMembershipModel).where(
            ScopeMembershipModel.user_id == user.id,
            ScopeMembershipModel.scope_type == "tenant",
            ScopeMembershipModel.scope_id == target_tenant_id,
        )
    )
    if membership is not None:
        membership.status = "revoked"
        membership.revoked_at = now
        for r in db.scalars(
            select(ScopeMembershipRoleModel).where(ScopeMembershipRoleModel.membership_id == membership.id)
        ).all():
            r.status = "revoked"
            r.revoked_at = now

    # 2. Revoke any pending invitations for this email in this business
    if user.email:
        for inv in db.scalars(
            select(ScopeInvitationModel).where(
                ScopeInvitationModel.email == user.email.strip().lower(),
                ScopeInvitationModel.scope_type == "tenant",
                ScopeInvitationModel.scope_id == target_tenant_id,
                ScopeInvitationModel.status == "pending",
            )
        ).all():
            inv.status = "revoked"

    # 3. Preserve the user account if they belong to other businesses; reassign primary tenant_id if needed
    remaining_memberships = db.scalars(
        select(ScopeMembershipModel).where(
            ScopeMembershipModel.user_id == user.id,
            ScopeMembershipModel.scope_type == "tenant",
            ScopeMembershipModel.scope_id != target_tenant_id,
            ScopeMembershipModel.status == "active",
        )
    ).all()

    if str(user.tenant_id or "") == target_tenant_id:
        if remaining_memberships:
            next_membership = remaining_memberships[0]
            user.tenant_id = str(next_membership.scope_id)
            next_role = db.scalar(
                select(ScopeMembershipRoleModel.role_name).where(
                    ScopeMembershipRoleModel.membership_id == next_membership.id,
                    ScopeMembershipRoleModel.status == "active",
                )
            )
            if next_role:
                user.role = next_role
        else:
            user.tenant_id = None

    db.commit()
    return {
        "success": True,
        "removedFromTenant": target_tenant_id,
        "accountRetained": bool(remaining_memberships),
        "message": "User removed from this business." if remaining_memberships else "User access removed.",
    }



@router.get("/me", response_model=SessionResponse, summary="Get the current user's session")
def me(
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> SessionResponse:
    if session.user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    
    user = db.get(UserModel, session.user_id)
    if user is not None:
        return _serialize_user_session(db, user, tenant_id=session.tenant_id, permissions=session.permissions or []).model_copy(
            update={"accessSurface": session.access_surface, "role": session.role,
                    "isTenantOwner": bool(not session.role_context_role and user.istenantowner and str(user.tenant_id) == str(session.tenant_id))}
        )

    # If not found in Postgres, check MongoDB for customer identity
    tenant_db_name = session.tenant_db_name
    if not tenant_db_name and session.tenant_id and session.tenant_id != "platform_control":
        tenant = db.get(TenantModel, session.tenant_id)
        if tenant:
            from app.db.mongo import build_runtime_database_name
            tenant_db_name = tenant.mongo_db_name or build_runtime_database_name(settings, tenant_slug=tenant.slug)

    if tenant_db_name:
        from app.db.mongo import get_runtime_mongo_database
        from app.repositories import customer_repository
        mongo_db = get_runtime_mongo_database(settings, database_name=tenant_db_name)
        customer = customer_repository.find_customer_by_id(mongo_db, session.user_id)
        if customer:
            return SessionResponse(
                id=str(customer.get("id")),
                email=customer.get("email"),
                role="customer",
                name=customer.get("name") or " ".join(filter(None, [customer.get("first_name"), customer.get("last_name")])),
                first_name=customer.get("first_name"),
                last_name=customer.get("last_name"),
                tenant_id=_resolve_tenant_slug(db, session.tenant_id),
                agency_id=None,
                isTenantOwner=False,
                addresses=customer.get("addresses", []),
                wishlist=customer.get("wishlist", []),
                permissions=[],
            )

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found.")
