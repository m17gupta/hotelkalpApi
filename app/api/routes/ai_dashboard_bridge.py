"""Compatibility & projection bridge connecting the AI Dashboard UI (3005) directly to Kalp Business API (:8000).

Enforces standard Business API authentication, session scopes, RBAC permissions,
and MongoDB redaction—never mocks records or weakens tenant boundaries.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from bson import ObjectId
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.permissions import PLATFORM_AUTHORITY_ROLES
from app.core.security import SessionContext, create_access_token, get_current_session
from app.db.models import (
    AuditEventModel,
    BusinessAllocationModel,
    BusinessLifecycleModel,
    RolesList,
    TenantModel,
    TenantWebsiteDomainModel,
    UserModel,
)
from app.db.mongo import get_mongo_client, get_runtime_mongo_database
from app.db.mongo_serialization import serialize_mongo
from app.db.session import get_db_session
from app.repositories.platform import create_audit_event
from app.services.auth import authenticate_user, get_user_permissions, normalize_identity_email
from app.services.business_utilization import compute_business_utilization, save_tenant_usage_limits
from app.services.database_explorer import redact_database_row
from app.services.security_audit import record_security_event
from app.services.vertical_overview import compute_platform_verticals_overview

router = APIRouter(tags=["AI Dashboard Bridge"])


class ConnectPayload(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


def _is_platform_session(session: SessionContext) -> bool:
    role = (session.role or "").strip().lower()
    perms = set(session.permissions or [])
    return role in PLATFORM_AUTHORITY_ROLES or "platform.registry.read" in perms or "*" in perms


def _normalize_dashboard_role(role: str | None, tenant_id: str | None) -> tuple[str, str]:
    raw = (role or "").strip().lower()
    if raw in {"platform_owner", "super_admin", "superadmin"}:
        return "super_admin", "platform_owner"
    if raw in {"platform_admin", "platform_staff"}:
        return "super_admin", "platform_admin"
    if raw in {"tenant_owner", "business_admin", "hotel_admin", "commerce_admin", "admin", "owner"}:
        return "business_admin", "tenant_owner"
    if raw in {"tenant_admin", "business_manager", "manager", "hotel_frontdesk"}:
        return "business_manager", "tenant_admin"
    if raw in {"tenant_staff", "staff", "operator", "hotel_housekeeping"}:
        return "operator", "staff"
    if not tenant_id:
        return "viewer", "viewer"
    return "operator", "staff"


def _allowed_mongo_dbs(db: Session, session: SessionContext, settings: Settings) -> list[str]:
    if _is_platform_session(session):
        client = get_mongo_client(settings.runtime_mongo_url)
        return sorted(
            name for name in client.list_database_names()
            if name not in {"admin", "local", "config"}
        )
    if session.tenant_id and session.tenant_id != "platform_control":
        tenant = db.get(TenantModel, session.tenant_id)
        if tenant and tenant.mongo_db_name:
            return [tenant.mongo_db_name]
    return []


def _require_db_access(db: Session, session: SessionContext, settings: Settings, db_name: str) -> None:
    if _is_platform_session(session):
        if "platform.registry.read" not in set(session.permissions or []) and "*" not in set(session.permissions or []):
            raise HTTPException(status_code=403, detail="Platform registry read permission required.")
        return
    if "data.business_database.inspect" not in set(session.permissions or []):
        raise HTTPException(status_code=403, detail="Database inspection permission required.")
    allowed = _allowed_mongo_dbs(db, session, settings)
    if db_name not in allowed:
        raise HTTPException(status_code=403, detail="Access denied for the requested database.")


@router.post("/api/auth/connect")
def dashboard_connect(
    payload: ConnectPayload,
    request: Request,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Authenticate an operator or business user via Kalp Business Core."""
    email = payload.username.strip()
    try:
        user = authenticate_user(db, email, payload.password)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            attempted = normalize_identity_email(email)
            known = db.scalar(
                select(UserModel).where(func.lower(func.trim(UserModel.email)) == attempted)
            )
            record_security_event(
                db,
                request,
                action="auth.ai_dashboard_login_failed",
                actor_user_id=str(known.id) if known else "anonymous",
                actor_email=attempted,
                subject_id=str(known.id) if known else attempted,
                tenant_id=known.tenant_id if known else None,
                description=f"Failed AI dashboard login attempt for {attempted}",
                status_code=401,
                commit=True,
            )
        raise HTTPException(status_code=401, detail="Invalid email or password.") from exc

    role_raw = (user.role or "").lower()
    if role_raw in {"customer", "guest"}:
        raise HTTPException(status_code=403, detail="Customer accounts cannot sign in to the dashboard.")

    tenant = db.get(TenantModel, user.tenant_id) if user.tenant_id else None
    expires_at = datetime.now(tz=UTC) + timedelta(hours=8)
    token = create_access_token(
        id=user.id,
        email=user.email,
        tenant_id=user.tenant_id,
        agency_id=user.agency_id,
        role=user.role,
        settings=settings,
        password_hash=user.hashed_password,
        expires_delta=expires_at - datetime.now(UTC),
    )

    try:
        create_audit_event(
            db,
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            action="auth.ai_dashboard.login",
            subject_type="user",
            subject_id=user.id,
            description=f"Signed in to AI Dashboard via Business Core: {user.email}",
        )
        db.commit()
    except Exception:
        db.rollback()

    app_role, role_profile = _normalize_dashboard_role(user.role, user.tenant_id)
    db_name = (tenant.mongo_db_name if tenant else None) or settings.runtime_mongo_db or "kalp_master"
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": expires_at.isoformat(),
        "role": app_role,
        "roleProfile": role_profile,
        "tenantId": user.tenant_id,
        "dbName": db_name,
        "companyName": tenant.display_name if tenant else None,
        "displayName": user.name or user.email,
        "apiSource": "kalp-business-api",
    }


@router.post("/api/auth/logout")
def dashboard_logout(
    session: SessionContext = Depends(get_current_session),
) -> dict[str, Any]:
    return {"ok": True, "user_id": session.user_id}


@router.get("/api/auth/role-contract")
def dashboard_role_contract(
    db: Session = Depends(get_db_session),
    _: SessionContext = Depends(get_current_session),
) -> dict[str, Any]:
    roles = db.scalars(select(RolesList).order_by(RolesList.role_name)).all()
    return {
        "role_profiles": [r.role_name for r in roles] or ["platform_owner", "platform_admin", "tenant_owner", "tenant_admin", "staff"],
        "api_source": "kalp-business-api",
    }


@router.get("/api/workflows/onboarding/businesses")
def dashboard_businesses(
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=250, ge=1, le=500),
    skip: int = Query(default=0, ge=0),
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """List businesses from Business Core PostgreSQL for the dashboard fleet view."""
    query = select(TenantModel)
    if not _is_platform_session(session):
        if not session.tenant_id or session.tenant_id == "platform_control":
            raise HTTPException(status_code=403, detail="Platform registry permission required.")
        query = query.where(TenantModel.id == session.tenant_id)
    elif "platform.registry.read" not in set(session.permissions or []) and "*" not in set(session.permissions or []):
        raise HTTPException(status_code=403, detail="Platform registry read permission required.")

    if q and q.strip():
        needle = q.strip()
        query = query.where(
            or_(
                TenantModel.display_name.icontains(needle, autoescape=True),
                TenantModel.slug.icontains(needle, autoescape=True),
            )
        )

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    tenants = db.scalars(query.order_by(TenantModel.created_at.desc()).offset(skip).limit(limit)).all()
    tenant_ids = [t.id for t in tenants]

    domains_by_tenant: dict[str, str] = {}
    allocations_by_tenant: dict[str, BusinessAllocationModel] = {}
    lifecycle_by_tenant: dict[str, str] = {}

    if tenant_ids:
        for d in db.scalars(select(TenantWebsiteDomainModel).where(TenantWebsiteDomainModel.tenant_id.in_(tenant_ids), TenantWebsiteDomainModel.active.is_(True))).all():
            if d.is_primary or d.tenant_id not in domains_by_tenant:
                domains_by_tenant[d.tenant_id] = d.host
        for alloc in db.scalars(select(BusinessAllocationModel).where(BusinessAllocationModel.tenant_id.in_(tenant_ids))).all():
            allocations_by_tenant[alloc.tenant_id] = alloc
        for lc in db.scalars(select(BusinessLifecycleModel).where(BusinessLifecycleModel.tenant_id.in_(tenant_ids))).all():
            lifecycle_by_tenant[lc.tenant_id] = lc.status

    items: list[dict[str, Any]] = []
    for t in tenants:
        alloc = allocations_by_tenant.get(t.id)
        enabled_modules = (
            [k for k, v in (alloc.modules_json or {}).items() if v is True]
            if alloc else list(t.feature_flags or [])
        )
        primary_domain = domains_by_tenant.get(t.id)
        items.append({
            "_id": t.id,
            "tenant_id": t.slug,
            "business_id": t.id,
            "tenant_key": t.slug,
            "company_name": t.display_name,
            "admin_email": t.admin_email or "",
            "account_type": t.vertical_packs or t.business_type or "workspace",
            "vertical_packs": t.vertical_packs,
            "provisioning_mode": t.infra_mode or "standard",
            "subscription_level": alloc.usage_preset if alloc else "standard",
            "primary_domain": primary_domain,
            "mongo_db_name": t.mongo_db_name,
            "public_profile": {
                "slug": t.slug,
                "visibility": "public" if primary_domain else "private",
                "primary_domain": primary_domain,
            },
            "enabled_module_keys": enabled_modules,
            "status": lifecycle_by_tenant.get(t.id, "active"),
            "created_at": t.created_at.isoformat() if t.created_at else None,
        })

    return {"items": items, "total": total, "api_source": "kalp-business-api"}


@router.get("/api/workflows/onboarding/businesses/{tenant_ref}")
def dashboard_business_detail(
    tenant_ref: str,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Fast single-business lookup by ID, slug, or Mongo DB name."""
    needle = tenant_ref.strip()
    t = db.scalar(
        select(TenantModel).where(
            or_(TenantModel.id == needle, TenantModel.slug == needle, TenantModel.mongo_db_name == needle)
        )
    )
    if t is None:
        raise HTTPException(status_code=404, detail="Business not found.")
    if not _is_platform_session(session) and str(t.id) != str(session.tenant_id):
        raise HTTPException(status_code=403, detail="Cross-tenant business lookup denied.")
    return {
        "_id": t.id,
        "tenant_id": t.slug,
        "business_id": t.id,
        "tenant_key": t.slug,
        "company_name": t.display_name,
        "vertical_packs": t.vertical_packs,
        "mongo_db_name": t.mongo_db_name,
        "api_source": "kalp-business-api",
    }


@router.get("/api/admin/permissions/contract")
def dashboard_permissions_contract(
    db: Session = Depends(get_db_session),
    _: SessionContext = Depends(get_current_session),
) -> dict[str, Any]:
    roles = db.scalars(select(RolesList).order_by(RolesList.role_name)).all()
    role_names = [r.role_name for r in roles]
    return {
        "role_profiles": role_names,
        "managed_app_roles": role_names or ["hotel_admin", "hotel_frontdesk", "hotel_housekeeping", "commerce_admin", "business_admin", "tenant_staff"],
        "assignable_statuses": ["active", "invited", "disabled"],
        "api_source": "kalp-business-api",
    }


@router.get("/api/admin/permissions/users")
def dashboard_permissions_users(
    tenant_id: str | None = Query(default=None),
    q: str = Query(default="", max_length=100),
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    target_tenant = None
    if tenant_id and tenant_id.strip():
        needle = tenant_id.strip()
        target_tenant = db.scalar(
            select(TenantModel).where(or_(TenantModel.id == needle, TenantModel.slug == needle))
        )
    if not _is_platform_session(session):
        if target_tenant and target_tenant.id != session.tenant_id:
            raise HTTPException(status_code=403, detail="Cross-tenant user inspection denied.")
        effective_tenant_id = session.tenant_id
    else:
        effective_tenant_id = target_tenant.id if target_tenant else tenant_id

    stmt = select(UserModel)
    if effective_tenant_id:
        stmt = stmt.where(UserModel.tenant_id == effective_tenant_id)
    else:
        stmt = stmt.where(UserModel.tenant_id.is_(None))
    if q.strip():
        stmt = stmt.where(or_(UserModel.email.icontains(q.strip(), autoescape=True), UserModel.name.icontains(q.strip(), autoescape=True)))
    users = db.scalars(stmt.order_by(UserModel.role, UserModel.email).limit(100)).all()
    return {
        "items": [
            {
                "_id": u.id,
                "name": u.name or u.email,
                "email": u.email,
                "role": u.role,
                "status": "active",
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
            for u in users
        ],
        "api_source": "kalp-business-api",
    }


@router.get("/api/platform/permissions/navigation")
def dashboard_navigation_permissions(
    session: SessionContext = Depends(get_current_session),
) -> dict[str, Any]:
    return {
        "role": session.role,
        "permissions": list(session.permissions or []),
        "is_platform": _is_platform_session(session),
    }


class DbSourcePayload(BaseModel):
    source_id: str | None = Field(default=None, max_length=80)
    label: str = Field(..., min_length=1, max_length=120)
    mongo_uri: str = Field(..., min_length=8, max_length=2000)
    is_active: bool = True


class UsageLimitsPayload(BaseModel):
    workflow_runs: int | None = Field(default=None, ge=0, le=1000000)
    website_generations: int | None = Field(default=None, ge=0, le=1000000)
    training_files: int | None = Field(default=None, ge=0, le=1000000)


class SemanticSearchPayload(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    chat_history: list[dict[str, Any]] = Field(default_factory=list)


def _mask_mongo_uri(uri: str) -> str:
    try:
        parsed = urlparse(uri)
        scheme = parsed.scheme or "mongodb"
        host = parsed.hostname or "mongo"
        port = f":{parsed.port}" if parsed.port else ""
        return f"{scheme}://{host}{port}"
    except Exception:
        return "mongodb://configured-source"


def _resolve_mongo_client(request: Request | None, settings: Settings):
    source_id = (request.headers.get("x-db-source-id") or "").strip() if request else ""
    if source_id and source_id != "default_env":
        master_db = get_runtime_mongo_database(settings, database_name=settings.runtime_mongo_db or "kalp_master")
        doc = master_db["ai_db_sources"].find_one({"source_id": source_id, "is_active": {"$ne": False}})
        if doc and doc.get("mongo_uri"):
            return get_mongo_client(str(doc["mongo_uri"]))
        raise HTTPException(status_code=404, detail=f"Database source '{source_id}' was not found or is inactive.")
    return get_mongo_client(settings.runtime_mongo_url)


def _resolve_requested_tenant_db(request: Request | None, db: Session, session: SessionContext) -> str | None:
    raw = ""
    if request:
        raw = (request.headers.get("x-tenant-context") or request.headers.get("x-tenant-slug") or "").strip()
    if not raw and session.tenant_id and session.tenant_id != "platform_control":
        raw = session.tenant_id
    if not raw or raw.lower() in {"platform", "platform_control", "central"}:
        return None
    tenant = db.scalar(select(TenantModel).where(or_(TenantModel.id == raw, TenantModel.slug == raw)))
    if not tenant:
        return None
    return (tenant.mongo_db_name or f"kp_{tenant.slug.replace('-', '_')}").strip()


@router.get("/api/db-sources")
def dashboard_db_sources(
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    items: list[dict[str, Any]] = [
        {
            "source_id": "default_env",
            "label": "Kalp Business Core Runtime MongoDB",
            "uri_hint": _mask_mongo_uri(settings.runtime_mongo_url),
            "is_default": True,
            "is_active": True,
        }
    ]
    if _is_platform_session(session):
        try:
            master_db = get_runtime_mongo_database(settings, database_name=settings.runtime_mongo_db or "kalp_master")
            for doc in master_db["ai_db_sources"].find({"is_active": {"$ne": False}}).sort("updated_at", -1):
                items.append({
                    "source_id": str(doc.get("source_id") or ""),
                    "label": str(doc.get("label") or doc.get("source_id") or "External MongoDB"),
                    "uri_hint": _mask_mongo_uri(str(doc.get("mongo_uri") or "")),
                    "is_default": False,
                    "is_active": bool(doc.get("is_active", True)),
                })
        except Exception:
            pass
    return {
        "items": items,
        "scope": "platform" if _is_platform_session(session) else session.tenant_id,
    }


@router.post("/api/db-sources")
def dashboard_upsert_db_source(
    payload: DbSourcePayload,
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    if not _is_platform_session(session):
        raise HTTPException(status_code=403, detail="Platform authority required to register external database sources.")
    raw_uri = payload.mongo_uri.strip()
    if not (raw_uri.startswith("mongodb://") or raw_uri.startswith("mongodb+srv://")):
        raise HTTPException(status_code=422, detail="Connection URI must begin with mongodb:// or mongodb+srv://")

    slug_base = re.sub(r"[^a-z0-9_-]+", "_", (payload.source_id or payload.label).strip().lower()).strip("_")
    source_id = slug_base[:64] or f"source_{int(datetime.now(UTC).timestamp())}"
    if source_id == "default_env":
        raise HTTPException(status_code=422, detail="'default_env' is reserved for the primary Kalp runtime database.")

    # Verify connectivity cleanly before saving without touching runtime default.
    try:
        test_client = get_mongo_client(raw_uri)
        test_client.admin.command("ping")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not connect to MongoDB source: {exc}") from exc

    master_db = get_runtime_mongo_database(settings, database_name=settings.runtime_mongo_db or "kalp_master")
    now_iso = datetime.now(UTC).isoformat()
    master_db["ai_db_sources"].update_one(
        {"source_id": source_id},
        {
            "$set": {
                "source_id": source_id,
                "label": payload.label.strip(),
                "mongo_uri": raw_uri,
                "uri_hint": _mask_mongo_uri(raw_uri),
                "is_active": payload.is_active,
                "updated_by": session.email or session.user_id,
                "updated_at": now_iso,
            }
        },
        upsert=True,
    )
    return {
        "status": "ok",
        "source": {
            "source_id": source_id,
            "label": payload.label.strip(),
            "uri_hint": _mask_mongo_uri(raw_uri),
            "is_default": False,
            "is_active": payload.is_active,
        },
    }


@router.delete("/api/db-sources/{source_id}")
def dashboard_delete_db_source(
    source_id: str,
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    if not _is_platform_session(session):
        raise HTTPException(status_code=403, detail="Platform authority required to remove database sources.")
    if source_id == "default_env":
        raise HTTPException(status_code=422, detail="Cannot remove the default Kalp runtime source.")
    master_db = get_runtime_mongo_database(settings, database_name=settings.runtime_mongo_db or "kalp_master")
    res = master_db["ai_db_sources"].delete_one({"source_id": source_id})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="DB source not found.")
    return {"status": "deleted", "source_id": source_id}


@router.get("/api/data/databases")
def dashboard_list_databases(
    request: Request,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> list[str]:
    source_id = (request.headers.get("x-db-source-id") or "").strip()
    if source_id and source_id != "default_env":
        if not _is_platform_session(session):
            raise HTTPException(status_code=403, detail="Platform authority required for external database sources.")
        client = _resolve_mongo_client(request, settings)
        return sorted(name for name in client.list_database_names() if name not in {"admin", "local", "config"})

    allowed = _allowed_mongo_dbs(db, session, settings)
    preferred = _resolve_requested_tenant_db(request, db, session)
    if preferred and preferred in allowed:
        return [preferred] + [name for name in allowed if name != preferred]
    return allowed


def _require_source_db_access(request: Request, db: Session, session: SessionContext, settings: Settings, db_name: str):
    source_id = (request.headers.get("x-db-source-id") or "").strip()
    if source_id and source_id != "default_env":
        if not _is_platform_session(session):
            raise HTTPException(status_code=403, detail="Platform authority required for external database sources.")
        client = _resolve_mongo_client(request, settings)
        return client[db_name]
    _require_db_access(db, session, settings, db_name)
    return get_runtime_mongo_database(settings, database_name=db_name)


@router.get("/api/data/{db_name}/collections")
def dashboard_list_collections(
    db_name: str,
    request: Request,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> list[dict[str, Any]]:
    mongo_db = _require_source_db_access(request, db, session, settings, db_name)
    out = []
    for name in sorted(mongo_db.list_collection_names()):
        try:
            count = int(mongo_db[name].estimated_document_count())
        except Exception:
            count = 0
        out.append({"name": name, "document_count": count})
    return out


@router.get("/api/data/{db_name}/stats")
def dashboard_db_stats(
    db_name: str,
    request: Request,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    mongo_db = _require_source_db_access(request, db, session, settings, db_name)
    try:
        db_stats = mongo_db.command("dbStats")
    except Exception:
        db_stats = {}

    col_stats: list[dict[str, Any]] = []
    for name in sorted(mongo_db.list_collection_names())[:120]:
        coll = mongo_db[name]
        try:
            cstats = mongo_db.command("collStats", name)
            count = int(cstats.get("count") or coll.estimated_document_count())
            size = int(cstats.get("size") or 0)
            avg_obj = int(cstats.get("avgObjSize") or (size // count if count > 0 else 0))
        except Exception:
            try:
                count = int(coll.estimated_document_count())
            except Exception:
                count = 0
            size = 0
            avg_obj = 0
        col_stats.append({
            "name": name,
            "count": count,
            "size": size,
            "avgObjSize": avg_obj,
        })

    return {
        "collections": col_stats,
        "dbStats": {
            "dataSize": int(db_stats.get("dataSize") or 0),
            "storageSize": int(db_stats.get("storageSize") or 0),
            "objects": int(db_stats.get("objects") or sum(c["count"] for c in col_stats)),
            "indexes": int(db_stats.get("indexes") or 0),
        },
        "database": db_name,
        "api_source": "kalp-business-api",
    }


@router.get("/api/data/{db_name}/export")
def dashboard_export_database(
    db_name: str,
    request: Request,
    collection: str | None = Query(default=None, max_length=120),
    collections: list[str] | None = Query(default=None),
    include_schema: bool = Query(default=True),
    limit_per_collection: int = Query(default=200, ge=1, le=500),
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Export a redacted JSON snapshot + structure of selected collections or the full database."""
    mongo_db = _require_source_db_access(request, db, session, settings, db_name)
    all_colls = sorted(mongo_db.list_collection_names())
    requested: list[str] = []
    if collection:
        requested.append(collection)
    if collections:
        for item in collections:
            for part in str(item).split(","):
                cleaned = part.strip()
                if cleaned and cleaned not in requested:
                    requested.append(cleaned)

    if requested:
        missing = [c for c in requested if c not in all_colls]
        if missing:
            raise HTTPException(status_code=404, detail=f"Collection(s) not found in '{db_name}': {', '.join(missing)}")
        target_colls = requested
    else:
        target_colls = all_colls[:60]

    collections_payload: dict[str, Any] = {}
    schema_structure: dict[str, Any] = {}
    total_exported = 0
    for cname in target_colls:
        coll = mongo_db[cname]
        total_cnt = int(coll.count_documents({}))
        docs = [redact_database_row(serialize_mongo(d)) for d in coll.find({}).limit(limit_per_collection)]
        total_exported += len(docs)
        if include_schema:
            fields: dict[str, dict[str, Any]] = {}
            for doc in docs[:50]:
                if not isinstance(doc, dict):
                    continue
                for k, v in doc.items():
                    entry = fields.setdefault(k, {"types": set(), "count": 0})
                    entry["count"] += 1
                    entry["types"].add("null" if v is None else type(v).__name__)
            sample_len = max(1, min(len(docs), 50))
            schema_structure[cname] = {
                "total_documents": total_cnt,
                "fields": [
                    {
                        "name": fname,
                        "types": sorted(fmeta["types"]),
                        "coverage_pct": round((fmeta["count"] / sample_len) * 100),
                    }
                    for fname, fmeta in fields.items()
                ],
                "indexes": list(coll.index_information().keys()),
            }

        collections_payload[cname] = {
            "total_documents": total_cnt,
            "exported_documents": len(docs),
            "truncated": total_cnt > len(docs),
            "documents": docs,
        }

    snapshot = {
        "database": db_name,
        "selected_collections": target_colls,
        "available_collections": all_colls,
        "include_schema": include_schema,
        "exported_at": datetime.now(UTC).isoformat(),
        "exported_by": session.email or session.user_id,
        "collection_count": len(target_colls),
        "exported_documents": total_exported,
        "redacted": True,
        "schema_structure": schema_structure if include_schema else None,
        "collections": collections_payload,
    }
    safe_db = re.sub(r"[^a-zA-Z0-9._-]+", "_", db_name)
    suffix = f"_{target_colls[0]}" if len(target_colls) == 1 else f"_{len(target_colls)}_tables"
    filename = f"{safe_db}{re.sub(r'[^a-zA-Z0-9._-]+', '_', suffix)}_snapshot.json"
    return Response(
        content=json.dumps(snapshot, indent=2, default=str),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/api/data/{db_name}/{collection_name}/documents")
def dashboard_collection_documents(
    db_name: str,
    collection_name: str,
    request: Request,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> list[dict[str, Any]]:
    mongo_db = _require_source_db_access(request, db, session, settings, db_name)
    docs = list(mongo_db[collection_name].find({}).skip(skip).limit(limit))
    return [redact_database_row(serialize_mongo(doc)) for doc in docs]


@router.get("/api/data/{db_name}/{collection_name}/schema")
def dashboard_collection_schema(
    db_name: str,
    collection_name: str,
    request: Request,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> list[dict[str, Any]]:
    mongo_db = _require_source_db_access(request, db, session, settings, db_name)
    docs = [redact_database_row(serialize_mongo(d)) for d in mongo_db[collection_name].find({}).limit(100)]
    total = len(docs)
    if not total:
        return []
    field_stats: dict[str, dict[str, Any]] = {}
    oid_re = re.compile(r"^[0-9a-fA-F]{24}$")
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        for k, v in doc.items():
            entry = field_stats.setdefault(k, {"types": set(), "count": 0})
            entry["count"] += 1
            if v is None:
                t = "Null"
            elif isinstance(v, bool):
                t = "Boolean"
            elif isinstance(v, list):
                t = "Array"
            elif isinstance(v, dict):
                t = "Object"
            elif isinstance(v, str) and oid_re.match(v):
                t = "ObjectId"
            else:
                t = type(v).__name__.capitalize()
            entry["types"].add(t)
    return [
        {
            "name": k,
            "type": ", ".join(sorted(v["types"])),
            "coverage": round((v["count"] / total) * 100),
        }
        for k, v in field_stats.items()
    ]


@router.get("/api/data/{db_name}/{collection_name}/indexes")
def dashboard_collection_indexes(
    db_name: str,
    collection_name: str,
    request: Request,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> list[dict[str, Any]]:
    mongo_db = _require_source_db_access(request, db, session, settings, db_name)
    indexes = mongo_db[collection_name].index_information()
    out: list[dict[str, Any]] = []
    for name, opts in indexes.items():
        key_map = dict(opts.get("key", []))
        out.append({
            "name": name,
            "key": key_map,
            "unique": bool(opts.get("unique", False)),
            "sparse": bool(opts.get("sparse", False)),
            "size": len(key_map) * 4096,
        })
    return out


@router.get("/api/data/{db_name}/find_by_id/{doc_id}")
def dashboard_find_by_id(
    db_name: str,
    doc_id: str,
    request: Request,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    mongo_db = _require_source_db_access(request, db, session, settings, db_name)
    candidates: list[Any] = [doc_id]
    if ObjectId.is_valid(doc_id):
        candidates.insert(0, ObjectId(doc_id))
    for cname in sorted(mongo_db.list_collection_names())[:80]:
        coll = mongo_db[cname]
        for candidate in candidates:
            doc = coll.find_one({"_id": candidate})
            if doc is not None:
                return {"collection": cname, "document": redact_database_row(serialize_mongo(doc))}
    raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found in '{db_name}'.")


@router.get("/api/diagnostic/{db_name}/analyze-schema")
def dashboard_analyze_schema(
    db_name: str,
    request: Request,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    mongo_db = _require_source_db_access(request, db, session, settings, db_name)
    collection_names = sorted(mongo_db.list_collection_names())[:80]
    lower_coll_map = {c.lower(): c for c in collection_names}
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str]] = set()
    linked_colls: set[str] = set()

    def _inspect_collection(name: str) -> tuple[str, int, int, list[dict[str, Any]]]:
        coll = mongo_db[name]
        try:
            count = int(coll.estimated_document_count())
        except Exception:
            count = 0
        try:
            stats = mongo_db.command("collStats", name)
            size_bytes = int(stats.get("size") or 0)
        except Exception:
            size_bytes = 0
        try:
            samples = list(coll.find({}).limit(3)) if count > 0 else []
        except Exception:
            samples = []
        return name, count, size_bytes, samples

    inspected: list[tuple[str, int, int, list[dict[str, Any]]]] = []
    if collection_names:
        with ThreadPoolExecutor(max_workers=min(8, len(collection_names))) as pool:
            inspected = list(pool.map(_inspect_collection, collection_names))

    for name, count, size_bytes, samples in inspected:
        for sample in samples:
            if not isinstance(sample, dict):
                continue
            for field_name in sample.keys():
                fl = str(field_name).lower()
                if fl in {"_id", "tenant_id", "business_id"}:
                    continue
                stem = ""
                if fl.endswith("_id") and len(fl) > 3:
                    stem = fl[:-3]
                elif fl.endswith("id") and len(fl) > 3 and field_name != "id":
                    stem = fl[:-2]
                if not stem:
                    continue
                target = (
                    lower_coll_map.get(stem)
                    or lower_coll_map.get(f"{stem}s")
                    or lower_coll_map.get(f"{stem}es")
                    or next((c for lc, c in lower_coll_map.items() if stem in lc and c != name), None)
                )
                if target and target != name:
                    edge_key = (name, target, str(field_name))
                    if edge_key not in seen_edges:
                        seen_edges.add(edge_key)
                        linked_colls.add(name)
                        linked_colls.add(target)
                        edges.append({
                            "id": f"e-{name}-{target}-{field_name}",
                            "source": name,
                            "target": target,
                            "label": str(field_name),
                            "data": {"field": str(field_name), "status": "inferred"},
                        })

        nodes.append({
            "id": name,
            "data": {
                "label": name,
                "count": count,
                "size": size_bytes,
                "orphaned": count == 0 and name not in linked_colls,
            },
        })

    # Re-evaluate orphaned status after all edges discovered
    for node in nodes:
        cname = node["id"]
        node["data"]["orphaned"] = node["data"]["count"] == 0 and cname not in linked_colls

    return {"nodes": nodes, "edges": edges, "database": db_name, "api_source": "kalp-business-api"}


@router.post("/api/diagnostic/{db_name}/semantic-search")
def dashboard_semantic_search(
    db_name: str,
    payload: SemanticSearchPayload,
    request: Request,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    mongo_db = _require_source_db_access(request, db, session, settings, db_name)
    colls = sorted(mongo_db.list_collection_names())[:80]
    tokens = [t for t in re.split(r"[^a-zA-Z0-9_]+", payload.query.lower()) if len(t) >= 2]
    scored: list[tuple[int, str, int, list[str]]] = []
    for cname in colls:
        score = 0
        clower = cname.lower()
        sample_doc = mongo_db[cname].find_one({})
        sample_keys = [str(k) for k in sample_doc.keys()] if isinstance(sample_doc, dict) else []
        for tok in tokens:
            if tok in clower:
                score += 4
            if any(tok in k.lower() for k in sample_keys):
                score += 2
        if score > 0:
            cnt = int(mongo_db[cname].estimated_document_count())
            scored.append((score, cname, cnt, sample_keys[:8]))

    scored.sort(key=lambda x: (-x[0], -x[2], x[1]))
    matched = [item[1] for item in scored[:6]]
    if not matched:
        summary = (
            f"No exact collection names matched '{payload.query}' in `{db_name}`. "
            f"Available collections ({len(colls)}): {', '.join(colls[:12])}{'...' if len(colls) > 12 else ''}."
        )
    else:
        details = "; ".join(f"{name} (~{cnt} docs, fields: {', '.join(keys[:5])})" for _, name, cnt, keys in scored[:4])
        summary = f"Matched {len(matched)} collection(s) in `{db_name}` for \"{payload.query}\": {details}."

    return {
        "message": summary,
        "matched_collections": matched,
        "query": payload.query,
        "database": db_name,
    }


@router.get("/api/collection/{collection_name}")
def dashboard_inspect_collection(
    collection_name: str,
    dbName: str | None = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=25, ge=1, le=100),
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    target_db = (dbName or settings.runtime_mongo_db or "kalp_master").strip()
    _require_db_access(db, session, settings, target_db)
    mongo_db = get_runtime_mongo_database(settings, database_name=target_db)
    coll = mongo_db[collection_name]
    total = int(coll.count_documents({}))
    docs = list(coll.find({}).skip(skip).limit(limit))
    rows = [redact_database_row(serialize_mongo(doc)) for doc in docs]
    return {"data": rows, "total": total, "skip": skip, "limit": limit}


@router.get("/api/logs")
def dashboard_system_logs(
    limit: int = Query(default=50, ge=1, le=200),
    session: SessionContext = Depends(require_permission("platform.audit.read")),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    stmt = select(AuditEventModel).order_by(AuditEventModel.created_at.desc()).limit(limit)
    rows = db.scalars(stmt).all()
    return {
        "items": [
            {
                "id": r.id,
                "timestamp": r.created_at.isoformat() if r.created_at else None,
                "level": "INFO" if (r.status_code or 200) < 400 else "ERROR",
                "action": r.action,
                "actor": r.actor_email or r.actor_user_id,
                "message": r.description or r.action,
                "tenant_id": r.tenant_id,
            }
            for r in rows
        ],
        "api_source": "kalp-business-api",
    }


@router.get("/api/usage/tenants")
def dashboard_usage_tenants(
    q: str | None = Query(default=None, max_length=120),
    vertical: str | None = Query(default=None, max_length=64),
    period: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=250, ge=1, le=500),
    skip: int = Query(default=0, ge=0),
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    tenant_filter: str | None = None
    if not _is_platform_session(session):
        if not session.tenant_id or session.tenant_id == "platform_control":
            raise HTTPException(status_code=403, detail="Platform or tenant access required.")
        tenant_filter = session.tenant_id
    elif "platform.registry.read" not in set(session.permissions or []) and "*" not in set(session.permissions or []):
        raise HTTPException(status_code=403, detail="Platform registry read permission required.")

    return compute_business_utilization(
        db,
        settings,
        query=q,
        vertical=vertical,
        tenant_id_filter=tenant_filter,
        period=period,
        limit=limit,
        skip=skip,
    )


@router.get("/api/platform/verticals-overview")
def platform_verticals_overview(
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return live PostgreSQL status, DB-seeded verticals, modules, business counts, and insights."""
    if session.role not in PLATFORM_AUTHORITY_ROLES:
        raise HTTPException(status_code=403, detail="Platform authority required for vertical registry.")
    perms = set(session.permissions or [])
    if "platform.registry.read" not in perms and "*" not in perms:
        raise HTTPException(status_code=403, detail="Platform registry read permission required.")
    try:
        return compute_platform_verticals_overview(db, settings)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Control database is unavailable for the verticals overview.") from exc


_ECOSYSTEM_LOOPBACK_TARGETS: tuple[dict[str, Any], ...] = (
    {"id": "api", "name": "kalp-business-api", "port": 8000, "paths": ["/health/live"], "start_cmd": "cd kalp-business-api/apps/api; .venv\\Scripts\\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000"},
    {"id": "admin", "name": "kalp_ai_dashboard", "port": 3005, "paths": ["/"], "start_cmd": "cd kalp_ai_dashboard/DB-Visualizer; npm run dev"},
    {"id": "mobile", "name": "kalp-mobile-next", "port": 5177, "paths": ["/"], "start_cmd": "cd kalp-mobile-next; npm run web"},
    {"id": "intel", "name": "kalp-intelligence", "port": 8090, "paths": ["/healthz"], "start_cmd": "cd kalp-intelligence/kalp-bodh; .venv\\Scripts\\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8090"},
    {"id": "console", "name": "kalp-platform-console", "port": 5180, "paths": ["/login", "/"], "start_cmd": "cd kalp-platform-console; npm run dev"},
    {"id": "ops", "name": "kalp-operations", "port": 8091, "paths": ["/health/live", "/"], "start_cmd": "./kalp --with-operations"},
    {"id": "runtime", "name": "kalp-site-runtime", "port": 8107, "paths": ["/demo", "/"], "start_cmd": "cd kalp-site-runtime; npm run dev"},
    {"id": "viz", "name": "kalp-ai (kalp-viz)", "port": 3006, "paths": ["/"], "start_cmd": "cd kalp-ai; npm run dev"},
)


def _probe_loopback_target(target: dict[str, Any]) -> dict[str, Any]:
    import time as _time
    import urllib.error
    import urllib.request

    port = int(target["port"])
    paths = target["paths"]
    for host in ("127.0.0.1", "localhost"):
        for path in paths:
            url = f"http://{host}:{port}{path}"
            started = _time.perf_counter()
            try:
                req = urllib.request.Request(url, method="GET")
                with urllib.request.urlopen(req, timeout=1.2) as resp:
                    latency_ms = round((_time.perf_counter() - started) * 1000, 1)
                    return {
                        "id": target["id"],
                        "name": target["name"],
                        "port": port,
                        "online": resp.status < 500,
                        "status_code": resp.status,
                        "latency_ms": latency_ms,
                        "url": url,
                        "start_cmd": target["start_cmd"],
                    }
            except urllib.error.HTTPError as exc:
                latency_ms = round((_time.perf_counter() - started) * 1000, 1)
                return {
                    "id": target["id"],
                    "name": target["name"],
                    "port": port,
                    "online": exc.code < 500,
                    "status_code": exc.code,
                    "latency_ms": latency_ms,
                    "url": url,
                    "start_cmd": target["start_cmd"],
                }
            except Exception:
                continue
    return {
        "id": target["id"],
        "name": target["name"],
        "port": port,
        "online": False,
        "status_code": None,
        "latency_ms": None,
        "url": f"http://localhost:{port}{paths[0]}",
        "start_cmd": target["start_cmd"],
    }


@router.get("/api/platform/ecosystem-health")
def platform_ecosystem_health(
    session: SessionContext = Depends(get_current_session),
) -> dict[str, Any]:
    """Probe allowlisted loopback ecosystem services from the API host."""
    if session.role not in PLATFORM_AUTHORITY_ROLES:
        raise HTTPException(status_code=403, detail="Platform authority required for ecosystem health.")
    if "platform.registry.read" not in (session.permissions or []) and "*" not in (session.permissions or []):
        raise HTTPException(status_code=403, detail="Platform registry read permission required.")
    with ThreadPoolExecutor(max_workers=len(_ECOSYSTEM_LOOPBACK_TARGETS)) as pool:
        services = list(pool.map(_probe_loopback_target, _ECOSYSTEM_LOOPBACK_TARGETS))
    return {
        "services": services,
        "online_count": sum(1 for s in services if s["online"]),
        "total_count": len(services),
        "api_source": "kalp-business-api",
    }


@router.put("/api/usage/tenant/{tenant_slug}/limits")
def dashboard_update_usage_limits(
    tenant_slug: str,
    payload: UsageLimitsPayload,
    session: SessionContext = Depends(require_permission("platform.registry.read")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    tenant = db.scalar(select(TenantModel).where(or_(TenantModel.slug == tenant_slug, TenantModel.id == tenant_slug)))
    if not tenant:
        raise HTTPException(status_code=404, detail=f"Business '{tenant_slug}' not found.")
    updated = save_tenant_usage_limits(
        settings,
        tenant_slug=tenant.slug,
        workflow_runs=payload.workflow_runs,
        website_generations=payload.website_generations,
        training_files=payload.training_files,
        updated_by=session.email or session.user_id,
    )
    return {"status": "ok", "limits": updated}


@router.get("/platform/utilization")
@router.get("/api/platform/utilization")
def platform_utilization_feed(
    q: str | None = Query(default=None, max_length=120),
    vertical: str | None = Query(default=None, max_length=64),
    period: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=250, ge=1, le=500),
    skip: int = Query(default=0, ge=0),
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Authoritative shared utilization snapshot consumed by Source (:8000), Console (:5180), and AI Brain (:3005)."""
    tenant_filter: str | None = None
    if not _is_platform_session(session):
        if not session.tenant_id or session.tenant_id == "platform_control":
            raise HTTPException(status_code=403, detail="Platform authority required for fleet utilization.")
        tenant_filter = session.tenant_id
    return compute_business_utilization(
        db,
        settings,
        query=q,
        vertical=vertical,
        tenant_id_filter=tenant_filter,
        period=period,
        limit=limit,
        skip=skip,
    )
