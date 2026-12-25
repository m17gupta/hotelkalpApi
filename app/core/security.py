from datetime import UTC, datetime, timedelta
from typing import Annotated
import uuid
import re
from fastapi import Cookie, Depends, Header, HTTPException, Response, status, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import ExpiredSignatureError, JWTError, jwt
from pydantic import BaseModel, ValidationError
from app.core.permissions import get_permissions_by_role, resolve_effective_permissions
from app.core.config import Settings, get_settings
from app.db.mongo import build_runtime_database_name
from sqlalchemy.orm import Session
from app.db.session import get_db_session
from app.repositories.platform import get_tenant_by_db_name, get_tenant_by_slug

http_bearer = HTTPBearer(auto_error=False)
ALGORITHM = "HS256"

from collections import OrderedDict
import time

_GUEST_TENANT_CACHE_MAX = 512
_GUEST_TENANT_CACHE: OrderedDict[str, tuple[float, tuple[str | None, str | None, str | None]]] = OrderedDict()
_GUEST_TENANT_CACHE_TTL = 300.0  # 5 minutes


def _cache_guest_tenant(cache_key: str, now: float, value: tuple[str | None, str | None, str | None]) -> None:
    _GUEST_TENANT_CACHE[cache_key] = (now, value)
    _GUEST_TENANT_CACHE.move_to_end(cache_key)
    while len(_GUEST_TENANT_CACHE) > _GUEST_TENANT_CACHE_MAX:
        _GUEST_TENANT_CACHE.popitem(last=False)


def clear_guest_tenant_cache() -> None:
    _GUEST_TENANT_CACHE.clear()


class TokenPayload(BaseModel):
    id: str
    email: str
    tenant_id: str | None = None
    agency_id: str | None = None
    role: str
    permissions: list[str] | None = None
    access_surface: str | None = None
    exp: int
    credential_revision: str | None = None


class SessionContext(BaseModel):
    role_context_role: str | None = None
    role_context_actor_role: str | None = None
    role_context_property_id: str | None = None
    user_id: str | None
    email: str | None
    tenant_id: str | None
    tenant_slug: str | None
    agency_id: str | None
    role: str
    permissions: list[str] | None = None
    tenant_db_name: str | None
    access_surface: str | None = None
    session_id: str | None = None
    credential_revision: str | None = None


def create_access_token(
    *,
    id: str,
    email: str,
    tenant_id: str | None = None,
    agency_id: str | None = None,
    role: str,
    permissions: list[str] | None = None,
    access_surface: str | None = None,
    settings: Settings,
    password_hash: str | None = None,
    expires_delta: timedelta = timedelta(hours=8),
) -> str:
    expire_at = datetime.now(tz=UTC) + expires_delta
    normalized_role = str(role or "").strip().lower()
    payload = {
        "id": id,
        "email": email,
        "role": normalized_role,
        "exp": int(expire_at.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    if password_hash:
        from app.services.account_sessions import credential_revision
        payload['credential_revision'] = credential_revision(password_hash, settings)
    if permissions is not None:
        payload["permissions"] = permissions
    if tenant_id:
        payload["tenant_id"] = str(tenant_id)
    if agency_id:
        payload["agency_id"] = str(agency_id)
    if access_surface:
        payload["access_surface"] = access_surface
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def decode_access_token(token: str, settings: Settings) -> TokenPayload:
    try:
        raw_payload = jwt.decode(token, settings.jwt_secret, algorithms=[ALGORITHM])
    except ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token expired",
        ) from exc
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        ) from exc

    try:
        return TokenPayload(**raw_payload)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        ) from exc


def get_tenant_slug(
    x_tenant_slug: Annotated[str | None, Header(alias="X-Tenant-Slug")] = None,
) -> str:
    if not x_tenant_slug:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-Tenant-Slug header is required for this operation.",
        )
    return x_tenant_slug


def _resolve_tenant_db_name(
    *,
    tenant_slug: str | None,
    x_tenant_db: str | None,
    settings: Settings,
) -> str | None:
    if not tenant_slug or tenant_slug == "platform_control":
        return None
    authoritative = build_runtime_database_name(settings, tenant_slug=tenant_slug)
    if x_tenant_db and x_tenant_db != authoritative and x_tenant_db.replace("-", "_") != authoritative:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Requested tenant database is outside the authenticated tenant scope.",
        )
    return authoritative


def clear_auth_session_cache() -> None:
    """Retained as a no-op compatibility hook (removed unused in-memory session cache)."""
    return None


def get_current_session(
    response: Response,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(http_bearer),
    x_tenant_db: Annotated[str | None, Header(alias="x-tenant-db")] = None,
    x_tenant_slug: Annotated[str | None, Header(alias="x-tenant-slug")] = None,
    x_tenant_id: Annotated[str | None, Header(alias="x-tenant-id")] = None,
    auth_token: Annotated[str | None, Header(alias="auth-token")] = None,
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db_session),
) -> SessionContext:
    if x_tenant_slug and str(x_tenant_slug).strip().lower() in {"undefined", "null", "none", ""}:
        x_tenant_slug = None
    if x_tenant_db and str(x_tenant_db).strip().lower() in {"undefined", "null", "none", ""}:
        x_tenant_db = None
    if x_tenant_id and str(x_tenant_id).strip().lower() in {"undefined", "null", "none", ""}:
        x_tenant_id = None

    referer = request.headers.get("referer")
    if referer and not x_tenant_slug and not x_tenant_db:
        from urllib.parse import urlparse
        try:
            path = urlparse(referer).path.strip("/")
            parts = path.split("/")
            if len(parts) > 1 and parts[0] in {"hotel-admin", "workspace"}:
                from urllib.parse import unquote
                x_tenant_slug = unquote(parts[1])
            elif parts and parts[0] and parts[0] not in {
                "login", "admin", "platform", "register", "api", "dashboard",
                "tenants", "agencies", "agency", "profile", "settings", "users", "roles",
                "billing", "subscription", "integrations", "notifications", "logs",
                "support", "help", "docs", "onboarding", "preview", "classic",
                "canvas", "desktop-login", "desktop-preview", "desktop-login-preview",
                "db", "qa", "prompts", "prompt-engine", "prompt-navigator",
                "hotel-admin", "hotel-management", "tour-management", "packages", "real-estate", "companion",
                "home", "terminal", "kalpbodh", "ai-training", "knowledge-sources",
                "orchestrator", "agent-shares", "navigation", "link", "shared",
                "workspace", "permissions", "registry", "businesses", "business-allocations",
                "mcp-plugins", "operations", "interface", "usage", "observability",
                "commerce", "languages", "analytics",
             }:
                x_tenant_slug = parts[0]
        except Exception:
            pass

    if x_tenant_slug and str(x_tenant_slug).strip().lower() in {"undefined", "null", "none", ""}:
        x_tenant_slug = None

    auth_token_cookie = (
        request.cookies.get(f"auth_token_{x_tenant_db}")
        or request.cookies.get(f"{x_tenant_db}_auth_token")
    )
    
    if auth_token_cookie is None:
        auth_token_cookie = request.cookies.get("auth_token")

    auth_token_header = (
        auth_token
        or request.headers.get("auth-token")
        or request.headers.get("auth_token")
    )

    candidates: list[str] = []
    if credentials and credentials.scheme.lower() == "bearer" and credentials.credentials:
        candidates.append(credentials.credentials)
    if auth_token_header and auth_token_header not in candidates:
        candidates.append(auth_token_header)
    # An explicitly supplied credential is authoritative. A stale bearer must
    # not silently fall through to a different/new browser-cookie identity.
    if auth_token_cookie and not candidates:
        candidates.append(auth_token_cookie)

    for token in candidates:
        try:
            cached_token = getattr(request.state, "_decoded_token_payload", None)
            if isinstance(cached_token, tuple) and len(cached_token) == 2 and cached_token[0] == token:
                payload = cached_token[1].model_copy()
            else:
                payload = decode_access_token(token, settings)
            payload.role = str(payload.role or "").strip().lower()
            # Staff role/scope/grants are current database facts, not the old
            # login snapshot. Customer and signed service identities retain
            # their existing identity adapters.
            from app.db.models import UserModel
            from app.core.permissions import get_permissions_by_user
            principal = db.get(UserModel, payload.id) if payload.role != "customer" else None
            if principal is not None:
                payload.role = principal.role
                payload.agency_id = principal.agency_id
                if principal.tenant_id:
                    payload.tenant_id = principal.tenant_id
                elif principal.role not in {"platform_owner", "platform_admin", "platform_staff", "super_admin", "agency", "agency_admin", "agency_owner"}:
                    payload.tenant_id = None
                resolved_permissions = get_permissions_by_user(db, principal)
            else:
                resolved_permissions = resolve_effective_permissions(
                    payload.role,
                    payload.permissions or get_permissions_by_role(payload.role),
                )
            if payload.role == 'platform_staff' and request.method not in {'GET','HEAD','OPTIONS'}:
                own_account_routes={'/auth/logout','/auth/update-profile','/auth/sso','/auth/change-temporary-password'}
                route_path = request.url.path.removeprefix('/api')
                # This single mutation performs a fresh scoped permission check
                # in the endpoint. No other support writes are enabled.
                scoped_reset = request.method == 'POST' and re.fullmatch(r'/mobile/(?:access|platform-access)/[^/]+/reset-password', route_path)
                if route_path not in own_account_routes and not scoped_reset:
                    raise HTTPException(403, 'Platform staff access is limited to support and read-only diagnostics.')
            from app.db.models import TenantModel
            db_sync = db
            tenant_slug = None
            scoped_tenant_id = payload.tenant_id or "platform_control"
            scoped_database = None
            resolved_tenant_obj = None
            cached_membership = None
            cached_membership_key = None
            if payload.tenant_id and payload.tenant_id != "platform_control":
                tenant_row = db_sync.get(TenantModel, payload.tenant_id) or get_tenant_by_slug(db_sync, payload.tenant_id)
                if tenant_row:
                    resolved_tenant_obj = tenant_row
                    scoped_tenant_id = str(tenant_row.id)
                    tenant_slug = tenant_row.slug
                    scoped_database = tenant_row.mongo_db_name

            # Dynamic workspace switching: if request specifies x-tenant-slug or x-tenant-db,
            # resolve the target business and verify access (via platform authority, agency ownership,
            # primary tenant binding, or active ScopeMembershipModel).
            if (x_tenant_db or x_tenant_slug or x_tenant_id):
                selected_tenant = None
                if x_tenant_id:
                    selected_tenant = (
                        db_sync.get(TenantModel, str(x_tenant_id))
                        or get_tenant_by_slug(db_sync, str(x_tenant_id))
                    )
                if not selected_tenant and x_tenant_db:
                    selected_tenant = get_tenant_by_db_name(db_sync, x_tenant_db)
                    if not selected_tenant and "-" in x_tenant_db:
                        selected_tenant = get_tenant_by_db_name(db_sync, x_tenant_db.replace("-", "_"))
                    if not selected_tenant and "_" in x_tenant_db:
                        selected_tenant = get_tenant_by_db_name(db_sync, x_tenant_db.replace("_", "-"))
                if not selected_tenant and x_tenant_slug:
                    selected_tenant = (
                        get_tenant_by_slug(db_sync, str(x_tenant_slug))
                        or db_sync.get(TenantModel, str(x_tenant_slug))
                    )
                    if not selected_tenant and "-" in str(x_tenant_slug):
                        selected_tenant = get_tenant_by_slug(db_sync, str(x_tenant_slug).replace("-", "_"))
                    if not selected_tenant and "_" in str(x_tenant_slug):
                        selected_tenant = get_tenant_by_slug(db_sync, str(x_tenant_slug).replace("_", "-"))
                if selected_tenant is None:
                    is_platform_route = request.url.path.startswith(("/platform", "/health", "/auth", "/analytics"))
                    if is_platform_route and payload.role in {"platform_owner", "platform_admin", "platform_staff", "super_admin"}:
                        pass
                    else:
                        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Selected business is not registered.")
                else:
                    if x_tenant_id and str(x_tenant_id) not in {str(selected_tenant.id), selected_tenant.slug}:
                        raise HTTPException(403, 'Business identifiers do not match.')
                    if x_tenant_slug and str(x_tenant_slug) not in {
                        str(selected_tenant.id), selected_tenant.slug,
                        selected_tenant.slug.replace('-', '_'), selected_tenant.slug.replace('_', '-'),
                    }:
                        raise HTTPException(403, 'Business identifiers do not match.')
                    if x_tenant_db and str(x_tenant_db).replace('-', '_') != str(selected_tenant.mongo_db_name).replace('-', '_'):
                        raise HTTPException(403, 'Business identifiers do not match.')
                    has_access = False
                    if payload.role in {"platform_owner", "platform_admin", "platform_staff", "super_admin"}:
                        has_access = True
                    elif payload.role in {"agency", "agency_admin", "agency_owner"} and str(selected_tenant.agency_id) == str(payload.agency_id):
                        has_access = True
                    elif payload.role == "customer" and (
                        str(payload.tenant_id) == str(selected_tenant.id)
                        or str(payload.tenant_id) == str(selected_tenant.slug)
                    ):
                        has_access = True
                    elif principal and str(principal.tenant_id) in {str(selected_tenant.id), str(selected_tenant.slug)}:
                        has_access = True
                    elif principal:
                        from app.services.agency_business_access import shared_role
                        from app.db.models import ScopeMembershipModel
                        from sqlalchemy import select
                        membership = db_sync.scalar(
                            select(ScopeMembershipModel).where(
                                ScopeMembershipModel.user_id == principal.id,
                                ScopeMembershipModel.scope_type == "tenant",
                                ScopeMembershipModel.scope_id == str(selected_tenant.id),
                                ScopeMembershipModel.status == "active",
                            )
                        )
                        cached_membership = membership
                        cached_membership_key = (principal.id, str(selected_tenant.id))
                        if membership is not None:
                            has_access = True
                        elif payload.role in {'agency', 'agency_admin', 'agency_owner'} and shared_role(db, payload.agency_id, selected_tenant.id):
                            has_access = True

                    if has_access:
                        resolved_tenant_obj = selected_tenant
                        scoped_tenant_id = str(selected_tenant.id)
                        tenant_slug = str(selected_tenant.slug)
                        scoped_database = str(selected_tenant.mongo_db_name)
                    else:
                        if auth_token_cookie and token == auth_token_cookie and not (credentials and credentials.scheme.lower() == "bearer" and credentials.credentials):
                            continue
                        if payload.role in {"agency", "agency_admin", "agency_owner"}:
                            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Selected business is outside the agency scope.")
                        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Selected business is outside your authorized scope.")

            
            # Shared agency access is a business-scoped role, never agency-wide authority.
            if principal is not None and scoped_tenant_id != 'platform_control' and payload.role in {'agency', 'agency_admin', 'agency_owner'}:
                from app.services.agency_business_access import shared_role
                current_business = (
                    resolved_tenant_obj
                    if resolved_tenant_obj is not None and str(resolved_tenant_obj.id) == scoped_tenant_id
                    else db.get(TenantModel, scoped_tenant_id)
                )
                if current_business and str(current_business.agency_id) != str(payload.agency_id):
                    delegated_role = shared_role(db, payload.agency_id, scoped_tenant_id)
                    if delegated_role:
                        payload.role = delegated_role
                        from app.core.permissions import get_membership_permissions
                        resolved_permissions = get_membership_permissions(db, [delegated_role], scoped_tenant_id)
                    else:
                        # A direct membership below must resolve its own role; the original
                        # agency role cannot escape into an unrelated business.
                        from app.db.models import ScopeMembershipModel
                        from sqlalchemy import select
                        if cached_membership_key == (principal.id, scoped_tenant_id) and cached_membership is not None:
                            direct = cached_membership
                        else:
                            direct = db.scalar(select(ScopeMembershipModel).where(ScopeMembershipModel.user_id == principal.id,
                                ScopeMembershipModel.scope_type == 'tenant', ScopeMembershipModel.scope_id == scoped_tenant_id,
                                ScopeMembershipModel.status == 'active'))
                            cached_membership = direct
                            cached_membership_key = (principal.id, scoped_tenant_id)
                        if direct is None:
                            raise HTTPException(403, 'Shared business access is no longer active.')
                        payload.role = 'tenant_staff'
                        resolved_permissions = []

            # An explicit membership governs the selected business, including
            # the primary one. Never carry the primary role's grants across it.
            if principal is not None and scoped_tenant_id != "platform_control" and payload.role not in {
                "platform_owner", "platform_admin", "platform_staff", "super_admin", "agency", "agency_admin", "agency_owner"
            }:
                from app.db.models import ScopeMembershipModel, ScopeMembershipRoleModel
                from sqlalchemy import select
                if cached_membership_key == (principal.id, scoped_tenant_id) and cached_membership is not None:
                    scoped_membership = cached_membership
                else:
                    scoped_membership = db.scalar(select(ScopeMembershipModel).where(
                        ScopeMembershipModel.user_id == principal.id,
                        ScopeMembershipModel.scope_type == "tenant",
                        ScopeMembershipModel.scope_id == scoped_tenant_id,
                    ))
                if scoped_membership is not None:
                    if scoped_membership.status != "active":
                        raise HTTPException(403, "Business membership is no longer active.")
                    scoped_roles = db.scalars(select(ScopeMembershipRoleModel.role_name).where(
                        ScopeMembershipRoleModel.membership_id == scoped_membership.id,
                        ScopeMembershipRoleModel.status == "active",
                    )).all()
                    if not scoped_roles:
                        raise HTTPException(403, "Business membership has no active role.")
                    # The role controls delegation checks; grants come only from
                    # roles explicitly assigned in this membership.
                    payload.role = sorted(scoped_roles)[0]
                    from app.core.permissions import get_membership_permissions
                    resolved_permissions = get_membership_permissions(db, list(scoped_roles), scoped_tenant_id)

            context = SessionContext(
                user_id=payload.id,
                email=payload.email,
                tenant_id=scoped_tenant_id,
                tenant_slug=tenant_slug or payload.tenant_id,
                tenant_db_name=scoped_database or _resolve_tenant_db_name(
                    tenant_slug=tenant_slug or payload.tenant_id,
                    x_tenant_db=scoped_database or x_tenant_db,
                    settings=settings,
                ),
                role=payload.role,
                agency_id=payload.agency_id,
                permissions=resolved_permissions,
                access_surface=payload.access_surface,
            )
            
            if principal is not None:
                from app.services.account_sessions import observe_session, credential_revision
                context.session_id = observe_session(db, principal, payload, token, request, settings, scoped_tenant_id)
                context.credential_revision = credential_revision(principal.hashed_password, settings)
                from app.services.temporary_passwords import pending_change
                if pending_change(db, principal.id) and (request.method, request.url.path.removeprefix('/api')) not in {
                    ('GET', '/auth/me'), ('POST', '/auth/logout'), ('POST', '/auth/change-temporary-password')
                }:
                    raise HTTPException(403, {'code': 'password_change_required', 'message': 'Choose a new password before continuing.'})
            from app.services.role_context import apply as apply_role_context
            from app.core.hotel_staff import apply as apply_hotel_staff
            from app.services.business_lifecycle import enforce_business_status
            enforce_business_status(db, context, request)
            from app.services.access_control import apply_business_permissions
            resolved = apply_business_permissions(db, apply_hotel_staff(db, apply_role_context(db, context, request)), request)
            request.state.authorized_business_id = resolved.tenant_id
            request.state.business_activity_actor = {
                "id": resolved.user_id,
                "email": principal.email if principal is not None else resolved.email,
                "name": principal.name if principal is not None else None,
                "principal_type": "account" if principal is not None else "customer" if resolved.role == "customer" else None,
                "role": resolved.role,
                "access_surface": resolved.access_surface,
            }
            return resolved
        except HTTPException as e:
            if e.detail == "Token expired":
                if auth_token_cookie and token == auth_token_cookie:
                    response.delete_cookie("auth_token")
                    response.delete_cookie(f"auth_token_{x_tenant_db}")
            if token == candidates[-1]:
                if auth_token_cookie and token == auth_token_cookie and not (credentials and credentials.scheme.lower() == "bearer" and credentials.credentials):
                    continue
                raise e
    
    if request.headers.get('x-kalp-role-context'):
        raise HTTPException(401, 'Sign in before using a role context.')
    permissions = get_permissions_by_role(role_name="guest", db=db)
    tenant_id = None
    tenant_slug = None
    if x_tenant_db:
        cache_key = f"db:{x_tenant_db}"
        now = time.time()
        cached = _GUEST_TENANT_CACHE.get(cache_key)
        if cached and (now - cached[0] < _GUEST_TENANT_CACHE_TTL):
            _GUEST_TENANT_CACHE.move_to_end(cache_key)
            tenant_id, tenant_slug, x_tenant_db = cached[1]
        else:
            tenant = get_tenant_by_db_name(db, x_tenant_db)
            if not tenant and "-" in x_tenant_db:
                tenant = get_tenant_by_db_name(db, x_tenant_db.replace("-", "_"))
            if not tenant and "_" in x_tenant_db:
                tenant = get_tenant_by_db_name(db, x_tenant_db.replace("_", "-"))
            if tenant:
                tenant_slug = tenant.slug
                tenant_id = tenant.id
                # Only cache verified tenants so arbitrary untrusted headers cannot evict/bloat cache.
                _cache_guest_tenant(cache_key, now, (tenant_id, tenant_slug, x_tenant_db))
    elif x_tenant_slug:
        cache_key = f"slug:{x_tenant_slug}"
        now = time.time()
        cached = _GUEST_TENANT_CACHE.get(cache_key)
        if cached and (now - cached[0] < _GUEST_TENANT_CACHE_TTL):
            _GUEST_TENANT_CACHE.move_to_end(cache_key)
            tenant_id, tenant_slug, x_tenant_db = cached[1]
        else:
            from app.db.models import TenantModel
            tenant = get_tenant_by_slug(db, str(x_tenant_slug))
            if not tenant and "-" in x_tenant_slug:
                tenant = get_tenant_by_slug(db, x_tenant_slug.replace("-", "_"))
            if not tenant and "_" in x_tenant_slug:
                tenant = get_tenant_by_slug(db, x_tenant_slug.replace("_", "-"))
            if not tenant:
                tenant = db.get(TenantModel, str(x_tenant_slug))
            if tenant:
                tenant_slug = tenant.slug
                tenant_id = tenant.id
                x_tenant_db = tenant.mongo_db_name
                _cache_guest_tenant(cache_key, now, (tenant_id, tenant_slug, x_tenant_db))
            
    context = SessionContext(
        user_id=None,
        email=None,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
        tenant_db_name=x_tenant_db,
        role="guest",
        agency_id=None,
        permissions=permissions
    )

    from app.services.business_lifecycle import enforce_business_status
    enforce_business_status(db, context, request)
    from app.services.access_control import apply_guest_business_permissions
    return apply_guest_business_permissions(db, context, request)
