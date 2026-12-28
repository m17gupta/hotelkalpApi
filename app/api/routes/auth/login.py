from datetime import UTC, datetime, timedelta
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status, Header
from sqlalchemy.orm import Session
from app.core.config import Settings, get_settings
from app.core.security import SessionContext, create_access_token, get_current_session
from app.db.session import get_db_session
from app.schemas.requests import LoginRequest
from app.schemas.responses import LoginResponse
from app.services.auth import authenticate_user, get_user_permissions
from app.repositories.platform import create_audit_event
from app.services.security_audit import record_security_event
from app.services.auth import normalize_identity_email
from app.db.models import UserModel
from sqlalchemy import func, select

router = APIRouter(tags=["auth - Login"])


def _promote_customer_login_metadata(mongo_db_name: str, user_email: str, settings: Settings) -> None:
    """Record first/last login timestamps in tenant MongoDB without blocking the login response."""
    try:
        import re
        from app.db.mongo import get_runtime_mongo_database

        mongo_db = get_runtime_mongo_database(settings, database_name=mongo_db_name)
        now_iso = datetime.now(tz=UTC).isoformat()
        email_pattern = {"$regex": f"^{re.escape(user_email.strip())}$", "$options": "i"}
        for coll_name in ("customers", "hotel_customers", "guests", "crm_contacts"):
            try:
                coll = mongo_db[coll_name]
                coll.update_many(
                    {"email": email_pattern, "firstLoginAt": {"$in": [None, ""]}},
                    {"$set": {"firstLoginAt": now_iso, "hasLoggedIn": True}},
                )
                coll.update_many(
                    {"email": email_pattern},
                    {"$set": {"lastLoginAt": now_iso, "hasLoggedIn": True}},
                )
            except Exception:
                pass
    except Exception:
        pass


@router.post("/login", response_model=LoginResponse, summary="Authenticate and issue a session")
def login(
    response: Response,
    payload: LoginRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    x_tenant_db: str | None = Header(None, alias="x-tenant-db"),
) -> LoginResponse:
    from app.api.routes.auth.users import _serialize_user_session

    try:
        user = authenticate_user(db, payload.email, payload.password)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            attempted = normalize_identity_email(payload.email)
            known = db.scalar(
                select(UserModel).where(func.lower(func.trim(UserModel.email)) == attempted)
            )
            record_security_event(
                db, request, action="auth.login_failed",
                actor_user_id=str(known.id) if known else "anonymous",
                actor_email=attempted,
                subject_id=str(known.id) if known else attempted,
                tenant_id=known.tenant_id if known else None,
                description=f"Failed login attempt for {attempted}",
                metadata={
                    "reason": "wrong_password" if known else "unknown_user",
                    "attempted_email": attempted,
                },
                status_code=401, commit=True,
            )
        raise
    from app.services.temporary_passwords import pending_change
    from app.services.account_sessions import aware
    pending = pending_change(db, user.id)
    if pending and aware(pending.expires_at) <= datetime.now(UTC):
        raise HTTPException(403, 'Temporary password expired. Use your available verified OTP sign-in or request another reset.')
    expires_at = datetime.now(tz=UTC) + timedelta(hours=8)
    if pending:
        expires_at = min(expires_at, aware(pending.expires_at))

    role = (user.role or "").lower()

    if role not in ("platform_owner", "platform_admin", "platform_staff", "super_admin", "superadmin"):
        from app.db.models import ScopeMembershipModel
        all_memberships = db.scalars(
            select(ScopeMembershipModel).where(
                ScopeMembershipModel.user_id == user.id,
                ScopeMembershipModel.scope_type == "tenant",
            )
        ).all()
        if all_memberships:
            target_scope_id = None
            if payload.tenant_slug and payload.tenant_slug != "platform_control":
                from app.repositories import platform as platform_repository
                target_tenant = platform_repository.get_tenant_by_slug(db, payload.tenant_slug)
                if target_tenant:
                    target_scope_id = str(target_tenant.id)
            elif user.tenant_id:
                target_scope_id = str(user.tenant_id)
            scoped = [m for m in all_memberships if target_scope_id and str(m.scope_id) == target_scope_id]
            relevant = scoped if scoped else all_memberships
            if not any(m.status == "active" for m in relevant):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Your account is inactive. Contact your administrator.",
                )

    if (payload.login_surface or "").strip().lower() == "business":
        if role in ("platform_owner", "platform_admin", "platform_staff", "super_admin", "superadmin"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="System administrators must sign in from the System Admin login.",
            )
        if role in ("customer", "guest"):
            from app.db.models import ScopeMembershipModel
            has_tenant_membership = db.scalar(
                select(ScopeMembershipModel.id).where(
                    ScopeMembershipModel.user_id == user.id,
                    ScopeMembershipModel.scope_type == "tenant",
                    ScopeMembershipModel.status == "active",
                ).limit(1)
            )
            if not has_tenant_membership:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Customer accounts cannot sign in to the Business workspace.",
                )

    tenant_id = None
    agency_id = None

    if role == "customer" or "tenant" in role or user.tenant_id:
        tenant_id = user.tenant_id
    elif "agency" in role:
        agency_id = user.agency_id
        if payload.tenant_slug and payload.tenant_slug != "platform_control":
            from app.repositories import platform as platform_repository
            target_tenant = platform_repository.get_tenant_by_slug(db, payload.tenant_slug)
            if target_tenant and target_tenant.agency_id == user.agency_id:
                tenant_id = target_tenant.id
    elif role in ("platform_admin", "platform_owner", "super_admin"):
        if payload.tenant_slug and payload.tenant_slug != "platform_control":
            from app.repositories import platform as platform_repository
            target_tenant = platform_repository.get_tenant_by_slug(db, payload.tenant_slug)
            if target_tenant:
                tenant_id = target_tenant.id

    from app.services.invitations import get_user_accessible_workspaces
    workspaces = get_user_accessible_workspaces(db, user)

    # If tenant_slug was provided, check if user is a member of that workspace
    if payload.tenant_slug and payload.tenant_slug != "platform_control":
        matching_ws = next((w for w in workspaces if w.get("slug") == payload.tenant_slug or str(w.get("id")) == payload.tenant_slug), None)
        if matching_ws:
            tenant_id = matching_ws["id"]
    elif not tenant_id and workspaces and role != "customer" and not role.startswith("platform"):
        primary = next((w for w in workspaces if w.get("isPrimary")), workspaces[0])
        tenant_id = primary["id"]

    try:
        create_audit_event(
            db, tenant_id=tenant_id, actor_user_id=user.id,
            action="auth.login", subject_type="user", subject_id=user.id,
            description=f"User logged in: {user.email}",
        )
        db.commit()
    except Exception:
        db.rollback()

    # Promote guest -> customer on first successful login (no SQL migration needed)
    if role in ("customer", "guest") and tenant_id and user.email:
        try:
            from app.db.models import TenantModel

            tenant_row = db.get(TenantModel, tenant_id)
            mongo_db_name = getattr(tenant_row, "mongo_db_name", None) if tenant_row else None
            if mongo_db_name:
                background_tasks.add_task(
                    _promote_customer_login_metadata,
                    mongo_db_name,
                    user.email,
                    settings,
                )
        except Exception:
            pass

    permissions = get_user_permissions(db, user.id, tenant_id, agency_id)
    session_payload = _serialize_user_session(db, user, tenant_id=tenant_id, permissions=permissions)

    token = create_access_token(
        id=user.id, email=user.email, tenant_id=session_payload.tenant_id or tenant_id, agency_id=agency_id,
        role=user.role, # permissions=permissions, 
        settings=settings, password_hash=user.hashed_password,
        expires_delta=expires_at - datetime.now(UTC),
    )

    cookie_keys = ["auth_token"]
    if x_tenant_db:
        cookie_keys.extend([f"auth_token_{x_tenant_db}", f"{x_tenant_db}_auth_token"])
    for ck in cookie_keys:
        response.set_cookie(
            key=ck, value=token, httponly=False, secure=True,
            samesite="none", max_age=1440 * 60, path="/",
        )

    return LoginResponse(
        access_token=token,
        expires_at=expires_at.isoformat(),
        session=session_payload,
        permissions=permissions,
        workspaces=workspaces,
    )


@router.post("/logout", summary="End the current session")
def logout(
    response: Response,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
):
    if session.user_id:
        if session.session_id:
            from app.db.models import AccountSessionModel
            active_session = db.get(AccountSessionModel, session.session_id)
            if active_session and active_session.user_id == session.user_id:
                active_session.revoked_at = datetime.now(UTC)
                db.commit()
        try:
            create_audit_event(
                db, tenant_id=session.tenant_id, actor_user_id=session.user_id,
                action="auth.logout", subject_type="user", subject_id=session.user_id,
                description=f"User logged out: {session.email}",
            )
            db.commit()
        except Exception:
            db.rollback()

    keys = ["auth_token"]
    if session.tenant_db_name:
        keys.extend([f"auth_token_{session.tenant_db_name}", f"{session.tenant_db_name}_auth_token"])
    for k in keys:
        response.delete_cookie(key=k, httponly=False, secure=True, samesite="none", path="/")

    return {
        "access_token": "",
        "expires_at": datetime.now(tz=UTC).isoformat(),
        "session": None,
        "success": True,
    }
