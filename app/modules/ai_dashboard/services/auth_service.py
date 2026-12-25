import logging
import re
from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.role_contract import (
    ROLE_SWITCH_MATRIX,
    can_write_role,
    normalize_app_role,
    normalize_role_profile,
    role_profile_from_app,
)
from app.modules.ai_dashboard.core.security import decode_access_token, verify_password
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager
from app.modules.ai_dashboard.services.db_source_service import DEFAULT_DB_SOURCE_ID, get_db_source_service
from app.modules.ai_dashboard.services.session_service import get_session_service

logger = logging.getLogger(__name__)


class ConnectPayload(BaseModel):
    username: str
    password: str


def _normalize_username(username: str) -> str:
    return (username or "").strip()


def normalize_role(role: str | None, tenant_id: str | None = None) -> str:
    return normalize_app_role(role, tenant_id)


def _email_ci_regex(email: str) -> Dict[str, str]:
    return {"$regex": f"^{re.escape(email)}$", "$options": "i"}


def _as_auth_context(payload: Dict[str, Any]) -> Dict[str, Any]:
    username = str(payload.get("username") or payload.get("sub") or "").strip()
    tenant_id = str(payload.get("tenant_id") or "").strip() or None
    role = normalize_role(payload.get("role"), tenant_id)
    role_profile = normalize_role_profile(payload.get("role_profile") or payload.get("role"), tenant_id)
    db_name = str(payload.get("db_name") or "").strip() or tenant_id
    company_name = str(payload.get("company_name") or "").strip() or None

    if not username:
        raise HTTPException(status_code=401, detail="Invalid token payload: missing username")

    if role == "business_admin" and not tenant_id:
        raise HTTPException(status_code=401, detail="Invalid token payload: missing tenant_id")

    return {
        "username": username,
        "role": role,
        "role_profile": role_profile,
        "tenant_id": tenant_id,
        "db_name": db_name,
        "company_name": company_name,
    }


TENANT_SCOPED_ROLE_PROFILES = {"tenant_owner", "tenant_admin", "staff", "ai_agent", "viewer"}


def _is_tenant_scoped_role_profile(role_profile: str | None) -> bool:
    return str(role_profile or "").strip() in TENANT_SCOPED_ROLE_PROFILES


async def _resolve_requested_tenant_context(
    session_auth_context: Dict[str, Any],
    request: Request,
) -> tuple[str | None, str | None]:
    requested_tenant = (
        str(request.headers.get("x-tenant-context") or "").strip()
        or str(request.query_params.get("tenant_context") or "").strip()
        or None
    )
    session_role = normalize_role(
        session_auth_context.get("role"),
        session_auth_context.get("tenant_id"),
    )
    session_tenant_id = str(session_auth_context.get("tenant_id") or "").strip() or None
    session_company_name = str(session_auth_context.get("company_name") or "").strip() or None

    if session_role != "super_admin":
        if requested_tenant and requested_tenant != session_tenant_id:
            raise HTTPException(status_code=403, detail="Cannot switch into another tenant context")
        return session_tenant_id, session_company_name

    if not requested_tenant:
        return None, None

    client = connection_manager.get_client(settings.MONGODB_URI)
    master_db = client[settings.MONGODB_DB]
    tenant_doc = await master_db["onboarded_businesses"].find_one(
        {
            "$or": [
                {"tenant_id": requested_tenant},
                {"tenant_key": requested_tenant},
            ]
        },
        {
            "tenant_id": 1,
            "company_name": 1,
        },
    )
    if not tenant_doc:
        raise HTTPException(status_code=404, detail="Selected tenant context not found")

    tenant_id = str(tenant_doc.get("tenant_id") or requested_tenant).strip() or requested_tenant
    company_name = str(tenant_doc.get("company_name") or "").strip() or tenant_id
    return tenant_id, company_name


def _resolve_role_view(role_profile: str, requested_role_view: str | None, tenant_id: str | None) -> str:
    base_profile = normalize_role_profile(role_profile, tenant_id)
    if not requested_role_view:
        return base_profile
    candidate = normalize_role_profile(requested_role_view, tenant_id)
    allowed = ROLE_SWITCH_MATRIX.get(base_profile, [base_profile])
    if candidate not in allowed:
        return base_profile
    if _is_tenant_scoped_role_profile(candidate) and not tenant_id:
        return base_profile
    return candidate


class AuthService:
    """
    Authenticates both super admin and tenant business-admin users.
    """

    @staticmethod
    async def _validate_mongo() -> None:
        try:
            client = connection_manager.get_client(settings.MONGODB_URI)
            await client.admin.command("ping")
        except Exception as exc:
            text = str(exc)
            if "resolution lifetime expired" in text or "DNS operation timed out" in text:
                detail = (
                    "Failed to resolve MongoDB DNS (SRV). "
                    "Check internet/DNS/VPN/firewall, or switch to a non-SRV mongodb:// Atlas URI."
                )
            elif "ReplicaSetNoPrimary" in text or "No replica set members match selector \"Primary()\"" in text:
                detail = (
                    "MongoDB Atlas has no reachable PRIMARY from this environment right now. "
                    "Reads may work on secondaries, but login/session and other writes require a PRIMARY. "
                    "Check Atlas cluster health/election status, IP allowlist, and outbound TLS/SSL interception."
                )
            elif "SSL handshake failed" in text or "tlsv1 alert internal error" in text.lower():
                detail = (
                    "MongoDB TLS handshake failed for at least one replica-set node. "
                    "Check firewall/proxy SSL inspection, system clock, and Atlas network allowlist."
                )
            else:
                detail = f"Failed to connect to MongoDB: {exc}"
            raise HTTPException(
                status_code=503,
                detail=detail,
            ) from exc

    @staticmethod
    async def _authenticate_super_admin(
        username: str,
        password: str,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> Optional[Dict[str, Any]]:
        if username != settings.ADMIN_USERNAME:
            return None

        if not verify_password(password, settings.ADMIN_PASSWORD_HASH):
            raise HTTPException(status_code=401, detail="Invalid credentials")

        token_payload = {
            "sub": username,
            "username": username,
            "role": "super_admin",
            "role_profile": "platform_owner",
            "db_name": settings.MONGODB_DB,
        }
        return await get_session_service().issue_tokens(
            base_claims=token_payload,
            username=username,
            role="super_admin",
            tenant_id=None,
            db_name=settings.MONGODB_DB,
            company_name=None,
            display_name="Super Admin",
            user_agent=user_agent,
            ip_address=ip_address,
        )

    @staticmethod
    async def _authenticate_business_user(
        username: str,
        password: str,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> Dict[str, Any]:
        client = connection_manager.get_client(settings.MONGODB_URI)
        master_db = client[settings.MONGODB_DB]

        onboarded = await master_db["onboarded_businesses"].find_one(
            {"admin_email": _email_ci_regex(username)}
        )
        if not onboarded:
            raise HTTPException(status_code=401, detail="Invalid credentials")

        tenant_id = str(onboarded.get("tenant_id") or "").strip()
        if not tenant_id:
            raise HTTPException(status_code=401, detail="Tenant mapping is missing for this account")

        tenant_db = client[tenant_id]
        user_doc = await tenant_db["users"].find_one({"email": _email_ci_regex(username)})
        if not user_doc:
            raise HTTPException(status_code=401, detail="Invalid credentials")

        user_role = normalize_role(user_doc.get("role"), tenant_id)
        user_role_profile = normalize_role_profile(user_doc.get("role"), tenant_id)
        if user_role == "super_admin":
            user_role = "business_admin"
            user_role_profile = "tenant_owner"
        if user_role not in {"business_admin", "business_manager", "operator", "viewer"}:
            raise HTTPException(status_code=403, detail="Account does not have permitted business access")

        hashed_pw = str(user_doc.get("hashed_password") or "")
        if not hashed_pw or not verify_password(password, hashed_pw):
            raise HTTPException(status_code=401, detail="Invalid credentials")

        company_name = str(onboarded.get("company_name") or "").strip() or tenant_id
        display_name = str(user_doc.get("name") or "").strip() or company_name

        token_payload = {
            "sub": username,
            "username": username,
            "role": user_role,
            "role_profile": user_role_profile,
            "tenant_id": tenant_id,
            "db_name": tenant_id,
            "company_name": company_name,
        }
        return await get_session_service().issue_tokens(
            base_claims=token_payload,
            username=username,
            role=user_role,
            tenant_id=tenant_id,
            db_name=tenant_id,
            company_name=company_name,
            display_name=display_name,
            user_agent=user_agent,
            ip_address=ip_address,
        )

    @staticmethod
    async def authenticate_and_connect(
        payload: ConnectPayload,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> Dict[str, Any]:
        username = _normalize_username(payload.username)
        password = payload.password or ""

        if not username or not password:
            raise HTTPException(status_code=422, detail="Username and password are required")

        await AuthService._validate_mongo()

        admin_auth = await AuthService._authenticate_super_admin(
            username,
            password,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        if admin_auth:
            return admin_auth

        return await AuthService._authenticate_business_user(
            username,
            password,
            user_agent=user_agent,
            ip_address=ip_address,
        )


# Mocked token URL only for OpenAPI compatibility
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/connect")
oauth2_scheme_optional = OAuth2PasswordBearer(tokenUrl="/api/auth/connect", auto_error=False)


async def _resolve_auth_context_from_payload(payload: Dict[str, Any], request: Request) -> Dict[str, Any]:
    session_auth_context = _as_auth_context(payload)
    requested_role_view = (
        str(request.headers.get("x-role-view") or "").strip()
        or str(request.query_params.get("role_view") or "").strip()
        or None
    )
    tenant_context, tenant_company_name = await _resolve_requested_tenant_context(session_auth_context, request)
    effective_tenant_id = tenant_context or session_auth_context.get("tenant_id")
    effective_role_profile = _resolve_role_view(
        str(session_auth_context.get("role_profile") or session_auth_context.get("role") or ""),
        requested_role_view,
        effective_tenant_id,
    )
    effective_role = normalize_role(effective_role_profile, effective_tenant_id)
    effective_db_name = str(
        effective_tenant_id
        or session_auth_context.get("db_name")
        or settings.MONGODB_DB
    ).strip()
    effective_company_name = tenant_company_name or session_auth_context.get("company_name")
    auth_context = {
        **session_auth_context,
        "session_role": session_auth_context.get("role"),
        "session_role_profile": session_auth_context.get("role_profile"),
        "session_tenant_id": session_auth_context.get("tenant_id"),
        "session_db_name": session_auth_context.get("db_name"),
        "session_company_name": session_auth_context.get("company_name"),
        "tenant_context": tenant_context,
        "role_view": effective_role_profile,
        "role": effective_role,
        "role_profile": effective_role_profile,
        "tenant_id": effective_tenant_id,
        "db_name": effective_db_name,
        "company_name": effective_company_name,
    }
    session_id = str(payload.get("sid") or "").strip() or None
    await get_session_service().validate_access_session(
        session_id=session_id,
        username=auth_context["username"],
    )
    auth_context["session_id"] = session_id
    auth_context["ip_address"] = request.client.host if request.client else None
    auth_context["user_agent"] = request.headers.get("user-agent")
    return auth_context


async def _auth_context_from_core_session(
    request: Request,
    token: str | None,
) -> Dict[str, Any] | None:
    """Resolve auth_context from Kalp Business Core SessionContext when possible."""
    from app.core.config import get_settings as get_core_settings
    from app.core.permissions import PLATFORM_AUTHORITY_ROLES
    from app.core.security import get_current_session
    from app.db.session import get_session_factory

    core_settings = get_core_settings()
    db_gen_session = get_session_factory(core_settings.database_url)()
    try:
        try:
            core_session = get_current_session(
                request=request,
                credentials=None,
                auth_token_header=token or request.headers.get("auth-token"),
                db=db_gen_session,
                settings=core_settings,
            )
        except HTTPException:
            return None

        raw_role = (core_session.role or "").strip().lower()
        perms = set(core_session.permissions or [])
        is_platform = (
            raw_role in PLATFORM_AUTHORITY_ROLES
            or "platform.registry.read" in perms
            or "*" in perms
        )
        session_tenant = core_session.tenant_db_name or core_session.tenant_slug
        if session_tenant == "platform_control":
            session_tenant = None

        app_role = "super_admin" if is_platform else normalize_role(raw_role, session_tenant)
        role_profile = (
            "platform_owner"
            if raw_role in {"platform_owner", "super_admin", "superadmin"}
            else "platform_admin"
            if is_platform
            else normalize_role_profile(raw_role, session_tenant)
        )

        requested_tenant = (
            str(request.headers.get("x-tenant-context") or "").strip()
            or str(request.query_params.get("tenant_context") or "").strip()
            or None
        )
        if not is_platform and requested_tenant and requested_tenant not in {
            session_tenant,
            core_session.tenant_slug,
            core_session.tenant_id,
        }:
            raise HTTPException(
                status_code=403,
                detail="Cross-tenant access denied for current role",
            )

        effective_tenant_id = (requested_tenant if is_platform else None) or session_tenant
        effective_db_name = str(effective_tenant_id or settings.MONGODB_DB).strip()
        username = (core_session.email or core_session.user_id or "user").strip()

        return {
            "username": username,
            "user_id": core_session.user_id,
            "role": app_role,
            "role_profile": role_profile,
            "tenant_id": effective_tenant_id,
            "tenant_slug": core_session.tenant_slug,
            "db_name": effective_db_name,
            "company_name": None,
            "session_role": app_role,
            "session_role_profile": role_profile,
            "session_tenant_id": session_tenant,
            "session_db_name": session_tenant or settings.MONGODB_DB,
            "session_company_name": None,
            "tenant_context": requested_tenant if is_platform else None,
            "role_view": role_profile,
            "session_id": core_session.session_id,
            "permissions": list(perms),
            "ip_address": request.client.host if request.client else None,
            "user_agent": request.headers.get("user-agent"),
        }
    finally:
        db_gen_session.close()


async def get_current_auth_context(
    request: Request,
    token: str | None = Depends(oauth2_scheme_optional),
) -> Dict[str, Any]:
    core_ctx = await _auth_context_from_core_session(request, token)
    if core_ctx is not None:
        return core_ctx
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = decode_access_token(token)
        return await _resolve_auth_context_from_payload(payload, request)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Token validation failed: %s", exc)
        raise HTTPException(status_code=401, detail="Could not validate credentials") from exc


async def get_current_auth_context_optional(
    request: Request,
    token: str | None = Depends(oauth2_scheme_optional),
) -> Dict[str, Any]:
    candidate = token or request.query_params.get("auth_token")
    core_ctx = await _auth_context_from_core_session(request, candidate)
    if core_ctx is not None:
        return core_ctx
    if not candidate:
        raise HTTPException(status_code=401, detail="Authorization token required")
    try:
        payload = decode_access_token(candidate)
        return await _resolve_auth_context_from_payload(payload, request)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Optional token validation failed: %s", exc)
        raise HTTPException(status_code=401, detail="Could not validate credentials") from exc


def ensure_db_access(db_name: str, auth_context: Dict[str, Any]) -> None:
    role = normalize_role(auth_context.get("role"), auth_context.get("tenant_id"))
    tenant_id = auth_context.get("tenant_id")

    if role == "super_admin":
        return

    if role == "business_admin" and db_name == tenant_id:
        return

    if role in {"business_manager", "operator", "viewer"} and db_name == tenant_id:
        return

    raise HTTPException(status_code=403, detail="Access denied for requested database")


async def require_super_admin(
    auth_context: Dict[str, Any] = Depends(get_current_auth_context),
) -> Dict[str, Any]:
    role = normalize_role(
        auth_context.get("session_role") or auth_context.get("role"),
        auth_context.get("session_tenant_id"),
    )
    if role != "super_admin":
        raise HTTPException(status_code=403, detail="Super admin permission required")
    auth_context["session_role"] = role
    auth_context["session_role_profile"] = normalize_role_profile(
        auth_context.get("session_role_profile") or role,
        auth_context.get("session_tenant_id"),
    )
    return auth_context


async def require_platform_admin(
    auth_context: Dict[str, Any] = Depends(get_current_auth_context),
) -> Dict[str, Any]:
    role = normalize_role(auth_context.get("role"), auth_context.get("tenant_id"))
    role_profile = normalize_role_profile(
        auth_context.get("role_profile") or role,
        auth_context.get("tenant_id"),
    )
    if role_profile not in {"platform_owner", "platform_admin"}:
        raise HTTPException(status_code=403, detail="Platform admin permission required")
    auth_context["role"] = role
    auth_context["role_profile"] = role_profile
    return auth_context


def require_roles(*allowed_roles: str):
    normalized_allowed = {
        normalize_role(role, None) for role in allowed_roles
    }

    async def _require(auth_context: Dict[str, Any] = Depends(get_current_auth_context)) -> Dict[str, Any]:
        role = normalize_role(auth_context.get("role"), auth_context.get("tenant_id"))
        if role not in normalized_allowed:
            raise HTTPException(
                status_code=403,
                detail=f"Role '{role}' cannot access this resource",
            )
        auth_context["role"] = role
        auth_context["role_profile"] = role_profile_from_app(role, auth_context.get("tenant_id"))
        return auth_context

    return _require


async def require_write_access(
    auth_context: Dict[str, Any] = Depends(get_current_auth_context),
) -> Dict[str, Any]:
    role = normalize_role(auth_context.get("role"), auth_context.get("tenant_id"))
    if not can_write_role(role, auth_context.get("tenant_id")):
        raise HTTPException(status_code=403, detail="Write permission required")
    auth_context["role"] = role
    auth_context["role_profile"] = role_profile_from_app(role, auth_context.get("tenant_id"))
    return auth_context


async def get_current_mongo_uri(
    _auth_context: Dict[str, Any] = Depends(get_current_auth_context),
) -> str:
    """Dependency used by data/diagnostic services to retrieve connection URI."""
    return settings.MONGODB_URI


async def get_current_mongo_uri_for_explorer(
    request: Request,
    auth_context: Dict[str, Any] = Depends(get_current_auth_context),
) -> str:
    """
    Explorer-only URI resolver.
    Super admin can choose a saved DB source via header/query.
    Tenant/business roles always use default env URI.
    """
    source_id = (
        str(request.headers.get("x-db-source-id") or "").strip()
        or str(request.query_params.get("db_source_id") or "").strip()
    )
    if not source_id or source_id == DEFAULT_DB_SOURCE_ID:
        return settings.MONGODB_URI

    role = normalize_role(
        auth_context.get("session_role") or auth_context.get("role"),
        auth_context.get("session_tenant_id"),
    )
    if role != "super_admin":
        return settings.MONGODB_URI

    service = get_db_source_service()
    try:
        return await service.resolve_uri(source_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
