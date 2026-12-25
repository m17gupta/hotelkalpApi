import os
import re
import logging
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status, BackgroundTasks, Request
from typing import Literal
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.authz import require_permission
from app.services.business_categories import directory_payload
from app.core.config import Settings, get_settings
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.schemas.requests import (
    ConnectTenantGithubRequest,
    ConnectTenantVercelRequest,
    CreateTenantVercelProjectRequest,
    CreateTenantRequest,
    UpdateTenantRequest,
    ProvisionWebsiteRequest,
    UpdateTenantDeploymentRequest,
    RetryTenantVercelProjectDeploymentRequest,
)
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.platform import (
    create_tenant, delete_tenant, list_all_tenants, update_tenant,
    get_current_tenant_summary, sync_tenant_website_domains,
    sync_tenant_website_workspace, invalidate_tenant_directory_cache,
    get_tenant_or_raise,
)
from app.services.access_control import AGENCY_ROLES, PLATFORM_READ_ROLES
from app.repositories import platform as platform_repository
import json
import asyncio
from fastapi.responses import JSONResponse, StreamingResponse
from app.utils.deployment_logs.log_buffer import get_active_logs
from app.utils.deployment_logs.log_formatter import format_log
from app.db.models import TenantWebsiteDeploymentModel, TenantWebsiteModel

router = APIRouter()
logger = logging.getLogger(__name__)
_BOOTSTRAP_SLUG_RE = re.compile(r"[^a-z0-9]+")
_DIRECT_TENANT_DELETE_ROLES = {
    "platform_owner",
    "platform_admin",
    "super_admin",
    "superadmin",
}


class PrepareOnboardingBootstrapRequest(BaseModel):
    projectName: str = Field(min_length=2, max_length=120)
    requestedMode: str = Field(default="local_sandbox", pattern="^local_sandbox$")


class CalibrateSampleBusinessDataRequest(BaseModel):
    packs: list[str] = Field(default_factory=list)
    confirmSampleData: bool = False


class BusinessDeletionRequest(BaseModel):
    confirmBusinessSlug: str = Field(min_length=1, max_length=120)
    expectedImpactChecksum: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotencyKey: str = Field(min_length=8, max_length=120)
    reason: str = Field(min_length=10, max_length=500)
    purgeRuntimeDatabase: bool = False
    deleteWebsiteRepository: bool = False


class BusinessStatusChange(BaseModel):
    status: Literal['active', 'disabled']
    expectedRevision: int = Field(ge=0)
    confirmBusinessSlug: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=3, max_length=500)


@router.get('/tenants/{tenant_identifier}/lifecycle')
def business_lifecycle(tenant_identifier: str, request: Request, session=Depends(get_current_session), db: Session=Depends(get_db_session)):
    permissions = set(session.permissions or [])
    if not permissions.intersection({'platform.tenants.lifecycle.manage', 'platform.tenants.deletion.read'}):
        raise HTTPException(403, 'Business lifecycle permission is required.')
    try:
        tenant = _authorize_business_data_scope(db, session, tenant_identifier)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    from app.services.business_lifecycle import lifecycle_view
    return {**lifecycle_view(db, tenant.id), 'business': {'id': tenant.id, 'slug': tenant.slug, 'name': tenant.display_name},
        'canChangeStatus': 'platform.tenants.lifecycle.manage' in permissions and not getattr(session, 'role_context_role', None) and not getattr(request.app.state, 'mobile_read_only', False),
        'canRequestDeletion': {'platform.tenants.deletion.read', 'platform.tenants.deletion.request'} <= permissions and not getattr(session, 'role_context_role', None) and not getattr(request.app.state, 'mobile_read_only', False)}


@router.patch('/tenants/{tenant_identifier}/lifecycle')
def update_business_lifecycle(tenant_identifier: str, payload: BusinessStatusChange, request: Request,
        session=Depends(require_permission('platform.tenants.lifecycle.manage')), db: Session=Depends(get_db_session)):
    if getattr(session, 'role_context_role', None) or getattr(request.app.state, 'mobile_read_only', False):
        raise HTTPException(403, 'Business lifecycle changes are unavailable in this view.')
    try:
        tenant = _authorize_business_data_scope(db, session, tenant_identifier)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    if payload.confirmBusinessSlug != tenant.slug:
        raise HTTPException(422, 'Enter this business slug to confirm the status change.')
    from app.services.business_lifecycle import change_status
    return change_status(db, tenant, status=payload.status, revision=payload.expectedRevision,
        actor=session.user_id, reason=payload.reason.strip())


def _bootstrap_slug(value: str) -> str:
    return _BOOTSTRAP_SLUG_RE.sub("-", value.lower()).strip("-")[:48] or "kalp-project"


def _authorize_business_data_scope(
    db: Session, session: SessionContext, tenant_slug: str
):
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug)
    if tenant is None:
        tenant = platform_repository.get_tenant_by_id(db, tenant_slug)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_slug}' was not found.")
    if session.role in PLATFORM_READ_ROLES:
        return tenant
    if session.role in AGENCY_ROLES:
        if session.agency_id and str(tenant.agency_id) == str(session.agency_id):
            return tenant
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Business is outside the authenticated agency scope.",
        )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Business Data is available only in platform or agency scope.",
    )


def _user_accessible_tenant_summaries(
    db: Session,
    settings: Settings,
    session: SessionContext,
) -> list[dict[str, object]]:
    from app.db.models import UserModel
    from app.services.invitations import get_user_accessible_workspaces

    user = db.get(UserModel, session.user_id) if session.user_id else None
    if user is None:
        if session.tenant_slug:
            return [get_current_tenant_summary(db, settings, tenant_slug=session.tenant_slug)]
        return []

    workspaces = get_user_accessible_workspaces(db, user)
    summaries: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    for ws in workspaces:
        slug = ws.get("slug")
        if not slug:
            continue
        try:
            summary = get_current_tenant_summary(db, settings, tenant_slug=str(slug))
            tid = str(summary.get("id") or ws.get("id") or "")
            if tid and tid in seen_ids:
                continue
            if tid:
                seen_ids.add(tid)
            if ws.get("role"):
                summary["membershipRole"] = ws["role"]
            if ws.get("scopeType"):
                summary["scopeType"] = ws["scopeType"]
            summaries.append(summary)
        except NotFoundError:
            continue
    if not summaries and session.tenant_slug and session.tenant_slug != "platform_control":
        try:
            return [get_current_tenant_summary(db, settings, tenant_slug=session.tenant_slug)]
        except NotFoundError:
            pass
    return summaries


@router.get("/tenant")
def current_tenant(
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    if not session.user_id:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if session.role in ("platform_owner", "platform_admin", "super_admin"):
        return directory_payload(list_all_tenants(db, settings))
    if session.role in AGENCY_ROLES:
        if not session.agency_id:
            raise HTTPException(status_code=403, detail="An agency scope is required.")
        agency_tenants = list_all_tenants(db, settings, agency_id=session.agency_id)
        seen = {str(t.get("id")) for t in agency_tenants if t.get("id")}
        for extra in _user_accessible_tenant_summaries(db, settings, session):
            if str(extra.get("id")) not in seen:
                agency_tenants.append(extra)
                seen.add(str(extra.get("id")))
        return directory_payload(agency_tenants)
    summaries = _user_accessible_tenant_summaries(db, settings, session)
    if not summaries:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No accessible business found.")
    return directory_payload(summaries)


@router.get("/tenants")
def tenants(
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    if session.user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")

    if session.role in ("agency", "agency_admin", "agency_owner", "agency_staff"):
        agency_tenants = list_all_tenants(db, settings, agency_id=session.agency_id)
        seen = {str(t.get("id")) for t in agency_tenants if t.get("id")}
        for extra in _user_accessible_tenant_summaries(db, settings, session):
            if str(extra.get("id")) not in seen:
                agency_tenants.append(extra)
                seen.add(str(extra.get("id")))
        return directory_payload(agency_tenants)
    if session.role in ("platform_owner", "platform_admin", "super_admin") or "platform.tenants.manage" in (session.permissions or []):
        return directory_payload(list_all_tenants(db, settings))
    return directory_payload(_user_accessible_tenant_summaries(db, settings, session))


@router.get("/tenants/{tenant_slug}/data-audit")
def tenant_data_audit(
    tenant_slug: str,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.business_data_audit import audit_business_data

    try:
        _authorize_business_data_scope(db, session, tenant_slug)
        return {"data": audit_business_data(db, settings, tenant_slug=tenant_slug)}
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc


@router.get("/tenants/{tenant_slug}/data-feed")
def tenant_data_feed(
    tenant_slug: str,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.business_data_feed import build_business_data_feed

    try:
        _authorize_business_data_scope(db, session, tenant_slug)
        return {
            "data": build_business_data_feed(
                db, settings, tenant_slug=tenant_slug
            )
        }
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc


@router.post("/tenants", status_code=status.HTTP_201_CREATED)
def tenants_create(
    payload: CreateTenantRequest,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return create_tenant(
            db, settings, actor_user_id=session.user_id or "anonymous",
            agency_slug=payload.agency_slug, slug=payload.slug,
            display_name=payload.display_name, infra_mode=payload.infra_mode,
            vertical_pack=payload.vertical_pack, business_type=payload.business_type,
            admin_email=payload.admin_email, admin_password=payload.adminPassword,
            templates=payload.templates, tone_tags=payload.toneTags,
            primary_goal=payload.primaryGoal, master_prompt=payload.masterPrompt,
            primary_domains=payload.primary_domains, languages=payload.languages,
            primary_language=payload.primary_language, feature_flags=payload.feature_flags,
            dedicated_profile_id=payload.dedicated_profile_id,
            businessProfile=payload.businessProfile, brandAssets=payload.brandAssets,
            brandValue=payload.brandValue,
            localization=payload.localization.model_dump() if payload.localization else None,
            commerce=payload.commerce, mediaConfiguration=payload.mediaConfiguration,
            enabledModules=payload.enabledModules,
            business_blueprint=payload.business_blueprint, jobs=payload.jobs,
            website_seed=payload.website_seed,
            associate_actor_legacy=False,
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/tenants/{tenant_slug}/sample-data/calibrate")
def calibrate_sample_business_data(
    tenant_slug: str,
    payload: CalibrateSampleBusinessDataRequest,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.vertical_sample_data import calibrate_vertical_sample_data

    # Sample data is a registry operation, not platform account administration.
    if session.role not in {"platform_owner", "platform_admin", "super_admin"}:
        raise HTTPException(status_code=403, detail="Sample calibration requires a platform administrator or owner.")
    if settings.env not in {"development", "test", "testing", "staging"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Sample data calibration is restricted to development, test and staging environments.",
        )
    if not payload.confirmSampleData:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="confirmSampleData=true is required because this action writes labelled sample records.",
        )
    try:
        return {
            "data": calibrate_vertical_sample_data(
                db,
                settings,
                tenant_slug=tenant_slug,
                actor_user_id=session.user_id or "platform",
                requested_packs=payload.packs or None,
            )
        }
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


def bg_delete_tenant(
    settings: Settings,
    tenant_slug: str,
    purge_tenant_db: bool = False,
):
    from app.db.session import get_session_factory
    from app.services.platform import delete_tenant
    session_factory = get_session_factory(settings.database_url)
    db = session_factory()
    try:
        delete_tenant(
            db,
            settings,
            tenant_slug=tenant_slug,
            purge_tenant_db=purge_tenant_db,
        )
    except Exception:
        logger.exception(f"Background tenant deletion failed for {tenant_slug}")
    finally:
        db.close()


@router.delete("/tenants", status_code=status.HTTP_202_ACCEPTED)
def tenants_delete(
    background_tasks: BackgroundTasks,
    id: str = Query(..., description="The ID or slug of the tenant to delete"),
    purgeTenantDb: bool = Query(False, description="Also delete the isolated tenant database"),
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    if session.role in _DIRECT_TENANT_DELETE_ROLES:
        try:
            tenant = get_tenant_or_raise(db, tenant_slug=id)
        except NotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc

        if settings.env in {"test", "testing"}:
            try:
                delete_tenant(
                    db,
                    settings,
                    tenant_slug=id,
                    purge_tenant_db=purgeTenantDb,
                )
            except Exception as exc:
                if isinstance(exc, (NotFoundError, ValidationError, ConflictError, ValueError)):
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
                raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
            return {
                "success": True,
                "message": "Tenant deletion has been processed synchronously in test.",
                "tenant_slug": tenant.slug,
            }

        background_tasks.add_task(
            bg_delete_tenant,
            settings=settings,
            tenant_slug=id,
            purge_tenant_db=purgeTenantDb,
        )
        return {
            "success": True,
            "message": "Tenant deletion has been queued in the background.",
            "tenant_slug": tenant.slug,
        }

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "GOVERNED_DELETION_REQUIRED",
            "message": "Direct Business deletion is disabled. Review deletion impact and create a governed deletion request.",
            "impactPath": "/platform/tenants/{business}/deletion-impact",
            "requestPath": "/platform/tenants/{business}/deletion-requests",
        },
    )


@router.get("/tenants/{tenant_slug_or_id}/deletion-impact")
async def tenant_deletion_impact(
    tenant_slug_or_id: str,
    session: SessionContext = Depends(
        require_permission("platform.tenants.deletion.read")
    ),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.tenant_deletion import assess_business_deletion_impact

    try:
        tenant = _authorize_business_data_scope(db, session, tenant_slug_or_id)
        return {
            "data": await assess_business_deletion_impact(
                db, settings, tenant_slug_or_id=str(tenant.id)
            )
        }
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/tenants/{tenant_slug_or_id}/deletion-requests",
    status_code=status.HTTP_202_ACCEPTED,
)
async def tenant_deletion_request(
    tenant_slug_or_id: str,
    payload: BusinessDeletionRequest,
    session: SessionContext = Depends(
        require_permission("platform.tenants.deletion.request")
    ),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.tenant_deletion import (
        request_business_deletion,
        serialize_business_deletion_request,
    )

    try:
        tenant = _authorize_business_data_scope(db, session, tenant_slug_or_id)
        row, replay = await request_business_deletion(
            db,
            settings,
            tenant_slug_or_id=str(tenant.id),
            requested_by=session.user_id or session.email or "unknown",
            confirm_business_slug=payload.confirmBusinessSlug,
            expected_impact_checksum=payload.expectedImpactChecksum,
            idempotency_key=payload.idempotencyKey,
            reason=payload.reason,
            purge_runtime_database=payload.purgeRuntimeDatabase,
            delete_website_repository=payload.deleteWebsiteRepository,
        )
        return {"data": serialize_business_deletion_request(row, idempotent_replay=replay)}
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


class TenantSettingsError(BaseModel):
    detail: str
    contractVersion: Literal['business.tenant-settings.v1'] = 'business.tenant-settings.v1'
    code: str
    message: str
    correlationId: str
    retryable: bool = False
    outcomeUncertain: bool = False
    guidance: str = 'Review the requested settings and authorized business scope.'


def _tenant_settings_error(status_code: int, code: str, message: str) -> JSONResponse:
    correlation_id = uuid4().hex
    return JSONResponse(
        status_code=status_code,
        content=TenantSettingsError(detail=message, code=code, message=message,
                                    correlationId=correlation_id).model_dump(),
        headers={'Cache-Control': 'private, no-store', 'X-Correlation-ID': correlation_id},
    )


@router.patch(
    "/tenants/{id}",
    status_code=status.HTTP_200_OK,
    responses={
        403: {"description": "Business management or agency scope denied."},
        404: {"description": "Business not found."},
        409: {"model": TenantSettingsError, "description": "Business slug or runtime database binding cannot be changed by this endpoint."},
    },
)
async def tenants_update(
    id: str,
    payload: UpdateTenantRequest,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    if session.role not in {'platform_owner', 'platform_admin', 'super_admin'}:
        if session.role not in AGENCY_ROLES or not session.agency_id:
            return _tenant_settings_error(403, 'BUSINESS_SCOPE_DENIED', 'Business management scope is required.')
        tenant = platform_repository.get_tenant_by_id(db, id)
        if tenant is None or str(tenant.agency_id) != str(session.agency_id):
            return _tenant_settings_error(403, 'BUSINESS_SCOPE_DENIED', 'Business is outside the authenticated agency scope.')
        if 'agency_id' in payload.model_fields_set and str(payload.agency_id) != str(tenant.agency_id):
            return _tenant_settings_error(403, 'BUSINESS_TRANSFER_DENIED', 'Business transfers require platform governance.')
    if 'vertical_packs' in payload.model_fields_set:
        # Changing the registered domain boundary is platform governance, not a
        # normal business settings edit. Blueprint activation remains separate.
        if session.role not in {'platform_owner', 'platform_admin', 'super_admin'}:
            raise HTTPException(403, 'Business pack changes require platform governance.')
        if payload.vertical_packs is None:
            raise HTTPException(422, 'Business packs cannot be cleared.')
        if str(session.tenant_id) != id:
            raise HTTPException(403, 'Select this business before changing its packs.')
    try:
        return await update_tenant(db, settings, tenant_id=id, payload=payload.model_dump(exclude_unset=True))
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ConflictError as exc:
        return _tenant_settings_error(409, 'BUSINESS_IDENTITY_BINDING_CONFLICT', str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@router.post("/tenants/{tenant_slug}/website/sync")
def tenant_website_sync(
    tenant_slug: str,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return sync_tenant_website_domains(
            db, settings, actor_user_id=session.user_id, tenant_slug=tenant_slug,
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/tenants/{tenant_slug}/website/workspace/sync")
def tenant_website_workspace_sync(
    tenant_slug: str,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return sync_tenant_website_workspace(
            db, settings, actor_user_id=session.user_id or "system", tenant_slug=tenant_slug,
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/tenants/{tenant_identifier}/domains")
def get_tenant_domains(
    tenant_identifier: str,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    tenant = _authorize_business_data_scope(db, session, tenant_identifier)
    domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
    has_subdomain = any(d.active and d.domain_kind == "platform_subdomain" for d in domains)
    return {
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "subdomain_enabled": has_subdomain or "subdomain_login" in (tenant.feature_flags or []),
        "domains": [
            {
                "id": str(d.id),
                "host": d.host,
                "domain_kind": d.domain_kind,
                "active": d.active,
                "is_primary": d.is_primary,
                "ssl_status": d.ssl_status,
            }
            for d in domains
        ],
    }


class TenantDomainUpdateRequest(BaseModel):
    domains: list[str] = Field(default_factory=list)
    subdomain_enabled: bool = True


@router.post("/tenants/{tenant_identifier}/domains")
def update_tenant_domains(
    tenant_identifier: str,
    payload: TenantDomainUpdateRequest,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    tenant = _authorize_business_data_scope(db, session, tenant_identifier)
    flags = set(tenant.feature_flags or [])
    if payload.subdomain_enabled:
        flags.add("custom-domain")
        flags.add("subdomain_login")
    else:
        flags.discard("subdomain_login")
    tenant.feature_flags = sorted(list(flags))
    db.add(tenant)

    # 1. Update platform subdomains (e.g., nestcraft.localhost and nestcraft.kalptree.xyz)
    subdomain_hosts = [
        f"{tenant.slug}.{settings.website_root_host}",
        f"{tenant.slug}.localhost",
    ]
    for idx, sub_host in enumerate(subdomain_hosts):
        platform_repository.upsert_tenant_website_domain(
            db,
            tenant_id=str(tenant.id),
            host=sub_host,
            domain_kind="platform_subdomain",
            active=payload.subdomain_enabled,
            is_primary=(idx == 0),
        )

    # 2. Deactivate previous custom domains
    existing_domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
    for d in existing_domains:
        if d.domain_kind == "custom" and d.host not in payload.domains:
            d.active = False
            db.add(d)

    # 3. Upsert requested custom domains
    for host in payload.domains:
        h = host.strip().lower()
        if not h or h == subdomain_host:
            continue
        platform_repository.upsert_tenant_website_domain(
            db,
            tenant_id=str(tenant.id),
            host=h,
            domain_kind="custom",
            active=payload.subdomain_enabled,
        )

    db.commit()
    invalidate_tenant_directory_cache(
        tenant_id=str(tenant.id),
        slug=tenant.slug,
        agency_id=str(tenant.agency_id) if tenant.agency_id else None,
    )

    domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
    return {
        "success": True,
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "subdomain_enabled": payload.subdomain_enabled,
        "domains": [
            {
                "id": str(d.id),
                "host": d.host,
                "domain_kind": d.domain_kind,
                "active": d.active,
                "is_primary": d.is_primary,
                "ssl_status": d.ssl_status,
            }
            for d in domains
        ],
    }


@router.put("/tenants/{tenant_identifier}/deployment/vercel/connection", status_code=status.HTTP_200_OK)
def connect_tenant_vercel_deployment(
    tenant_identifier: str,
    payload: ConnectTenantVercelRequest,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
):
    from app.services.website_provisioning import connect_tenant_vercel_account

    tenant = platform_repository.get_tenant_by_id(db, tenant_identifier)
    if not tenant:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_identifier}' not found.")

    del session
    try:
        inventory = connect_tenant_vercel_account(
            tenant_id=str(tenant.id),
            token=payload.token,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return {
        "success": True,
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "provider": "github_vercel",
        **inventory,
    }


@router.put("/tenants/{tenant_identifier}/deployment/github/connection", status_code=status.HTTP_200_OK)
def connect_tenant_github_deployment(
    tenant_identifier: str,
    payload: ConnectTenantGithubRequest,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
):
    from app.services.website_provisioning import connect_tenant_github_account

    tenant = platform_repository.get_tenant_by_id(db, tenant_identifier)
    if not tenant:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_identifier}' not found.")

    del session
    try:
        inventory = connect_tenant_github_account(
            tenant_id=str(tenant.id),
            token=payload.token,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return {
        "success": True,
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "provider": "github",
        **inventory,
    }


@router.get("/tenants/{tenant_identifier}/deployment/vercel/projects", status_code=status.HTTP_200_OK)
def list_tenant_vercel_projects(
    tenant_identifier: str,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.website_provisioning import list_connected_vercel_projects

    tenant = platform_repository.get_tenant_by_id(db, tenant_identifier)
    if not tenant:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_identifier}' not found.")

    del session
    inventory = list_connected_vercel_projects(
        db,
        settings,
        tenant_id=str(tenant.id),
    )
    return {
        "success": True,
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "provider": "github_vercel",
        **inventory,
    }


@router.get("/tenants/{tenant_identifier}/deployment/github/repositories", status_code=status.HTTP_200_OK)
def list_tenant_github_repositories(
    tenant_identifier: str,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
):
    from app.services.website_provisioning import list_connected_github_repositories

    tenant = platform_repository.get_tenant_by_id(db, tenant_identifier)
    if not tenant:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_identifier}' not found.")

    del session
    inventory = list_connected_github_repositories(
        tenant_id=str(tenant.id),
    )
    return {
        "success": True,
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "provider": "github",
        **inventory,
    }


@router.post("/tenants/{tenant_identifier}/deployment/vercel/projects", status_code=status.HTTP_200_OK)
def create_tenant_vercel_project_record(
    tenant_identifier: str,
    payload: CreateTenantVercelProjectRequest,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.website_provisioning import create_tenant_vercel_project

    tenant = platform_repository.get_tenant_by_id(db, tenant_identifier)
    if not tenant:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_identifier}' not found.")

    del session
    try:
        inventory = create_tenant_vercel_project(
            db,
            settings,
            tenant_id=str(tenant.id),
            name=payload.name,
            repository_url=payload.repository_url,
            root_directory=payload.root_directory,
            team_id=payload.team_id,
            environment_variables=payload.environment_variables,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    invalidate_tenant_directory_cache(
        tenant_id=str(tenant.id),
        slug=tenant.slug,
        agency_id=str(tenant.agency_id) if tenant.agency_id else None,
    )
    return {
        "success": True,
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "provider": "github_vercel",
        **inventory,
    }


@router.post("/tenants/{tenant_identifier}/deployment/vercel/retry", status_code=status.HTTP_200_OK)
def retry_tenant_vercel_project_deployment(
    tenant_identifier: str,
    payload: RetryTenantVercelProjectDeploymentRequest | None = None,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.website_provisioning import retry_tenant_vercel_deployment

    tenant = platform_repository.get_tenant_by_id(db, tenant_identifier)
    if not tenant:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_identifier}' not found.")

    del session
    try:
        res_payload = retry_tenant_vercel_deployment(
            db,
            settings,
            tenant_id=str(tenant.id),
            environment_variables=payload.environment_variables if payload else None,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    invalidate_tenant_directory_cache(
        tenant_id=str(tenant.id),
        slug=tenant.slug,
        agency_id=str(tenant.agency_id) if tenant.agency_id else None,
    )
    return {
        "success": True,
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "provider": "github_vercel",
        **res_payload,
    }


@router.delete("/tenants/{tenant_identifier}/deployment/vercel", status_code=status.HTTP_200_OK)
def delete_tenant_vercel_project_deployment(
    tenant_identifier: str,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
):
    from app.services.website_provisioning import delete_tenant_website_deployment_records

    tenant = platform_repository.get_tenant_by_id(db, tenant_identifier)
    if not tenant:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_identifier}' not found.")

    del session
    delete_tenant_website_deployment_records(db, tenant_id=str(tenant.id))
    invalidate_tenant_directory_cache(
        tenant_id=str(tenant.id),
        slug=tenant.slug,
        agency_id=str(tenant.agency_id) if tenant.agency_id else None,
    )
    return {
        "success": True,
        "message": "Vercel deployment records deleted successfully",
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
    }


@router.get("/tenants/{tenant_identifier}/deployment", status_code=status.HTTP_200_OK)
def get_tenant_deployment_info(
    tenant_identifier: str,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.website_provisioning import (
        serialize_website_deployment,
        sync_tenant_vercel_deployment_record,
    )

    tenant = platform_repository.get_tenant_by_id(db, tenant_identifier)
    if not tenant:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_identifier}' not found.")

    deployment = platform_repository.get_tenant_website_deployment(db, tenant_id=str(tenant.id))
    deployment = sync_tenant_vercel_deployment_record(
        db,
        settings,
        tenant_id=str(tenant.id),
        deployment=deployment,
    )
    domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))

    return {
        "success": True,
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "website_deployment": serialize_website_deployment(deployment, domains=domains),
    }


@router.put("/tenants/{tenant_identifier}/deployment", status_code=status.HTTP_200_OK)
def update_tenant_deployment_info(
    tenant_identifier: str,
    payload: UpdateTenantDeploymentRequest,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
):
    from app.services.website_provisioning import (
        is_vercel_provider,
        normalize_optional_string,
        serialize_website_deployment,
    )

    tenant = platform_repository.get_tenant_by_id(db, tenant_identifier)
    if not tenant:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_identifier}' not found.")

    deployment = platform_repository.get_or_create_tenant_website_deployment(
        db, tenant_id=str(tenant.id), provider=payload.provider or "github_self_hosted"
    )

    current_provider = normalize_optional_string(payload.provider) or deployment.provider
    provider_is_vercel = is_vercel_provider(current_provider)
    fields_to_update = {}
    metadata_updates = {}

    if provider_is_vercel:
        if payload.provider is not None:
            fields_to_update["repo_name"] = None
            fields_to_update["repo_url"] = None
        if payload.repo_name is not None or payload.vercel_project_name is not None:
            metadata_updates["vercel_project_name"] = normalize_optional_string(
                payload.vercel_project_name or payload.repo_name
            )
            fields_to_update["repo_name"] = None
        if payload.repo_url is not None:
            if payload.deployment_url is None:
                fields_to_update["deployment_url"] = normalize_optional_string(payload.repo_url)
            fields_to_update["repo_url"] = None
        if payload.vercel_project_id is not None:
            metadata_updates["vercel_project_id"] = normalize_optional_string(
                payload.vercel_project_id
            )
    else:
        if payload.repo_name is not None:
            fields_to_update["repo_name"] = normalize_optional_string(payload.repo_name)
        if payload.repo_url is not None:
            fields_to_update["repo_url"] = normalize_optional_string(payload.repo_url)
        if payload.provider is not None:
            metadata_updates["vercel_project_id"] = None
            metadata_updates["vercel_project_name"] = None

    if payload.production_url is not None:
        fields_to_update["production_url"] = normalize_optional_string(payload.production_url)
    if payload.deployment_url is not None:
        fields_to_update["deployment_url"] = normalize_optional_string(payload.deployment_url)
    if payload.provider is not None:
        fields_to_update["provider"] = normalize_optional_string(payload.provider) or deployment.provider
    if payload.status is not None:
        fields_to_update["status"] = normalize_optional_string(payload.status) or deployment.status
    if payload.last_error is not None:
        fields_to_update["last_error"] = normalize_optional_string(payload.last_error)
    if payload.metadata is not None:
        metadata_updates.update(payload.metadata)
    if metadata_updates or payload.metadata is not None:
        existing_meta = deployment.metadata_json or {}
        fields_to_update["metadata_json"] = {**existing_meta, **metadata_updates}

    if fields_to_update:
        deployment = platform_repository.update_tenant_website_deployment(db, deployment, **fields_to_update)
        db.commit()
        # Deployment/domain rows are serialized into the cached tenant directory
        # and summary; drop those keys so updated URLs/status appear immediately.
        invalidate_tenant_directory_cache(
            tenant_id=str(tenant.id),
            slug=tenant.slug,
            agency_id=str(tenant.agency_id) if tenant.agency_id else None,
        )

    domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))

    return {
        "success": True,
        "message": "Tenant website deployment updated successfully",
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "website_deployment": serialize_website_deployment(deployment, domains=domains),
    }



@router.get("/onboarding-readiness")
def onboarding_readiness(
    requested_vertical_packs: list[str] = Query(default_factory=list),
    requested_vertical_pack: str | None = Query(default=None),
    infra_mode: str | None = None,
    dedicated_profile_id: str | None = None,
    _: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.services.platform import get_onboarding_readiness_report
    return get_onboarding_readiness_report(
        settings,
        db=db,
        requested_vertical_pack=requested_vertical_pack,
        requested_vertical_packs=requested_vertical_packs,
        infra_mode=infra_mode,
        dedicated_profile_id=dedicated_profile_id,
    )


@router.post("/onboarding-bootstrap/prepare")
def prepare_onboarding_bootstrap(
    payload: PrepareOnboardingBootstrapRequest,
    _: SessionContext = Depends(require_permission("platform.tenants.manage")),
    settings: Settings = Depends(get_settings),
):
    """Prepare non-secret local defaults; activation remains owned by Connections."""
    if settings.env not in {"development", "test", "testing"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Local sandbox defaults are available only in a controlled local or test "
                "environment. Staging must use its governed connection records and production "
                "remains fail-closed."
            ),
        )
    if settings.provisioning_profile not in {"disabled", "non-production"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Production provisioning cannot be bootstrapped from onboarding.",
        )

    slug = _bootstrap_slug(payload.projectName)
    environment_id = settings.environment_id or f"kalp-{slug}-local"
    return {
        "requestId": str(uuid4()),
        "status": "prepared_not_activated",
        "mode": "local_sandbox",
        "defaults": {
            "provisioningProfile": "non-production",
            "environmentId": environment_id,
            "publicWebUrl": "http://localhost:3000",
            "businessApiUrl": "http://127.0.0.1:8000",
        },
        "secretRequirements": [
            "KALPZERO_CONTROL_DATABASE_URL",
            "KALPZERO_JWT_SECRET",
            "KALPZERO_ENCRYPTION_KEY",
        ],
        "activation": {
            "authoritativeSource": "/platform/configuration",
            "validationEndpoint": "/platform/onboarding-readiness",
            "ready": False,
            "message": (
                "No secret was generated or stored. Apply the non-secret defaults through the "
                "approved deployment configuration, add secrets through the owning secret "
                "manager, then validate Connections."
            ),
        },
    }


@router.post("/tenants/{tenant_slug}/website/provision/github-self-hosted", status_code=status.HTTP_200_OK)
def provision_website_github_self_hosted(
    tenant_slug: str,
    payload: ProvisionWebsiteRequest,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    from app.repositories import platform as platform_repository
    from app.services.website_provisioning import provision_business_website, serialize_website_deployment

    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_slug}' not found.")

    try:
        deployment = provision_business_website(
            db,
            settings,
            tenant=tenant,
            actor_user_id=session.user_id or "system",
            admin_email=tenant.admin_email,
            primary_domains=payload.primary_domains,
            repository_url=payload.repository_url,
            provider="github_self_hosted",
        )

        domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
        return {
            "website_deployment": serialize_website_deployment(deployment, domains=domains),
        }
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


class CustomRepoRedeployRequest(BaseModel):
    repositoryUrl: str


def _run_redeploy_in_background(session_factory, tenant_id: str, deployment_id: str, repository_url: str, actor_user_id: str, settings: Settings):
    """Run redeploy_custom_repository in a background thread with its own DB session."""
    import logging
    bg_logger = logging.getLogger(__name__)
    db: Session = session_factory()
    try:
        from app.services.website_provisioning import redeploy_custom_repository
        tenant = platform_repository.get_tenant_by_id(db, tenant_id)
        deployment = platform_repository.get_tenant_website_deployment(db, tenant_id=tenant_id)
        if not tenant or not deployment:
            bg_logger.error(f"Background redeploy: tenant or deployment not found for {tenant_id}")
            return
        redeploy_custom_repository(
            db,
            settings,
            tenant=tenant,
            deployment=deployment,
            repository_url=repository_url,
            actor_user_id=actor_user_id,
        )
        bg_logger.info(f"Background redeploy completed for tenant {tenant_id}")
    except Exception as exc:
        bg_logger.error(f"Background redeploy failed for tenant {tenant_id}: {exc}")
        db.rollback()
    finally:
        db.close()


def _run_retry_in_background(session_factory, tenant_id: str, actor_user_id: str, settings: Settings):
    """Run retry_deployment in a background thread with its own DB session."""
    import logging
    bg_logger = logging.getLogger(__name__)
    db: Session = session_factory()
    try:
        from app.services.website_provisioning import retry_deployment
        tenant = platform_repository.get_tenant_by_id(db, tenant_id)
        deployment = platform_repository.get_tenant_website_deployment(db, tenant_id=tenant_id)
        if not tenant or not deployment:
            bg_logger.error(f"Background retry: tenant or deployment not found for {tenant_id}")
            return
        retry_deployment(
            db,
            settings,
            tenant=tenant,
            deployment=deployment,
            actor_user_id=actor_user_id,
        )
        bg_logger.info(f"Background retry completed for tenant {tenant_id}")
    except Exception as exc:
        bg_logger.error(f"Background retry failed for tenant {tenant_id}: {exc}")
        db.rollback()
    finally:
        db.close()


@router.post("/tenants/{tenant_slug}/website/redeploy-custom-repo", status_code=status.HTTP_200_OK)
def redeploy_tenant_website_custom_repo(
    tenant_slug: str,
    payload: CustomRepoRedeployRequest,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    import threading
    from app.db.session import get_session_factory
    from app.services.website_provisioning import serialize_website_deployment

    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_slug}' not found.")

    deployment = platform_repository.get_or_create_tenant_website_deployment(db, tenant_id=str(tenant.id))

    # Set initial provisioning status so the frontend can start polling
    deployment.status = "provisioning"
    deployment.last_error = None
    metadata = dict(deployment.metadata_json or {})
    metadata["build_logs"] = []
    metadata.pop("last_completed_stage", None)
    metadata["current_stage"] = "clone_repo"
    deployment.metadata_json = metadata
    deployment.repo_url = payload.repositoryUrl
    db.commit()

    # Start the redeploy in a background thread
    session_factory = get_session_factory(settings.database_url)
    thread = threading.Thread(
        target=_run_redeploy_in_background,
        args=(session_factory, str(tenant.id), str(deployment.id), payload.repositoryUrl, session.user_id or "system", settings),
        daemon=True,
    )
    thread.start()

    domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
    return {
        "success": True,
        "message": "Redeployment started in the background. Poll the deployment endpoint for status updates.",
        "website_deployment": serialize_website_deployment(deployment, domains=domains),
    }


@router.post("/tenants/{tenant_slug}/website/retry-deployment", status_code=status.HTTP_200_OK)
def retry_tenant_website_deployment(
    tenant_slug: str,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    import threading
    from app.db.session import get_session_factory
    from app.services.website_provisioning import serialize_website_deployment, REDEPLOY_STAGES

    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Tenant '{tenant_slug}' not found.")

    deployment = platform_repository.get_tenant_website_deployment(db, tenant_id=str(tenant.id))
    if not deployment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No deployment found for this tenant.")

    if deployment.status not in ("failed",):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot retry a deployment in '{deployment.status}' status. Only failed deployments can be retried.",
        )

    metadata = deployment.metadata_json or {}
    last_completed = metadata.get("last_completed_stage")
    resume_from = None
    if last_completed and last_completed in REDEPLOY_STAGES:
        completed_index = REDEPLOY_STAGES.index(last_completed)
        if completed_index + 1 < len(REDEPLOY_STAGES):
            resume_from = REDEPLOY_STAGES[completed_index + 1]

    # Set provisioning status immediately
    deployment.status = "provisioning"
    deployment.last_error = None
    db.commit()

    # Start retry in background thread
    session_factory = get_session_factory(settings.database_url)
    thread = threading.Thread(
        target=_run_retry_in_background,
        args=(session_factory, str(tenant.id), session.user_id or "system", settings),
        daemon=True,
    )
    thread.start()

    domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
    return {
        "success": True,
        "message": f"Retry started from stage '{resume_from or 'beginning'}'. Poll the deployment endpoint for updates.",
        "resume_from_stage": resume_from,
        "website_deployment": serialize_website_deployment(deployment, domains=domains),
    }


@router.get("/deployments/{deployment_id}/logs", response_model=list)
def get_deployment_logs(
    deployment_id: str,
    db: Session = Depends(get_db_session)
):
    """Retrieve full logs for a deployment (either historical or active)."""
    # 1. First check if it is active in the memory buffer
    active_logs = get_active_logs(deployment_id)
    if active_logs:
        return active_logs

    # 2. If not active, retrieve from database history model
    history = platform_repository.get_website_deployment_history(db, deployment_id=deployment_id)
    if not history:
        # Check old legacy deployment model just in case
        legacy = db.get(TenantWebsiteDeploymentModel, deployment_id)
        if legacy and legacy.metadata_json:
            return legacy.metadata_json.get("deployment_logs", [])
        raise HTTPException(status_code=404, detail="Deployment logs not found.")

    return history.runtime_metadata.get("deployment_logs", [])


@router.get("/deployments/{deployment_id}/logs/stream")
def stream_deployment_logs(
    deployment_id: str,
    db: Session = Depends(get_db_session)
):
    """Streams live deployment logs using Server-Sent Events (SSE)."""
    async def log_generator():
        last_index = 0
        while True:
            # Fetch new log lines from memory buffer
            new_logs = get_active_logs(deployment_id, start_index=last_index)
            if new_logs:
                for log_line in new_logs:
                    yield f"data: {json.dumps(log_line)}\n\n"
                last_index += len(new_logs)

            # Check if deployment is finished to close stream
            history = platform_repository.get_website_deployment_history(db, deployment_id=deployment_id)
            if history and history.status in ("succeeded", "failed"):
                # Final flush
                remaining = get_active_logs(deployment_id, start_index=last_index)
                for log_line in remaining:
                    yield f"data: {json.dumps(log_line)}\n\n"
                yield "data: [DONE]\n\n"
                break
                
            await asyncio.sleep(0.5)  # 500ms delay to poll next lines

    return StreamingResponse(
        log_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/deployments/{deployment_id}/live-logs/stream")
def stream_live_website_logs(
    deployment_id: str,
    db: Session = Depends(get_db_session)
):
    """Streams live website access logs, falling back to PM2 stdout logs."""
    deployment = platform_repository.get_website_deployment_history(db, deployment_id=deployment_id)
    metadata = {}
    tenant_id = None

    if deployment:
        metadata = deployment.runtime_metadata or {}
        tenant_id = deployment.tenant_id
    else:
        # Fallback to active configuration model
        active_config = db.get(TenantWebsiteDeploymentModel, deployment_id)
        if active_config:
            deployment = active_config
            metadata = active_config.metadata_json or {}
            tenant_id = active_config.tenant_id
        else:
            raise HTTPException(status_code=404, detail="Deployment not found.")

    process_name = None
    if tenant_id:
        website = db.scalar(select(TenantWebsiteModel).where(TenantWebsiteModel.tenant_id == tenant_id))
        if website:
            process_name = website.local_app_process_name

    if not process_name:
        process_name = metadata.get("local_app_process_name") or metadata.get("pm2_process_name")

    logger.info(
        "live website log stream requested deployment_id=%s website_id=%s process_name=%s metadata_keys=%s",
        deployment_id,
        getattr(deployment, "website_id", getattr(deployment, "id", None)),
        process_name,
        sorted(metadata.keys()),
    )

    def candidate_nginx_log_paths() -> list[Path]:
        if not process_name:
            return []
        return [Path("/var/log/nginx") / f"{process_name}-access.log"]

    def resolve_log_source() -> tuple[Path | None, str, list[Path]]:
        nginx_paths = candidate_nginx_log_paths()
        logger.info(
            "live website log stream candidates deployment_id=%s process_name=%s nginx_paths=%s",
            deployment_id,
            process_name,
            [str(path) for path in nginx_paths],
        )
        for log_path in nginx_paths:
            if log_path.exists():
                logger.info(
                    "live website log stream selected nginx deployment_id=%s process_name=%s path=%s",
                    deployment_id,
                    process_name,
                    log_path,
                )
                return log_path, "nginx", nginx_paths

        if process_name:
            pm2_dir = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~")) / ".pm2" / "logs"
            pm2_log_path = pm2_dir / f"{process_name}-out.log"
            logger.info(
                "live website log stream falling back to pm2 deployment_id=%s process_name=%s pm2_path=%s nginx_paths=%s",
                deployment_id,
                process_name,
                pm2_log_path,
                [str(path) for path in nginx_paths],
            )
            return pm2_log_path, "pm2", nginx_paths

        logger.warning("live website log stream has no process name deployment_id=%s", deployment_id)
        return None, "none", nginx_paths

    async def log_generator():
        if not process_name:
            logger.warning("live website log stream stopped without process deployment_id=%s", deployment_id)
            yield f"data: {json.dumps({'message': '[System] No active website process configured for this deployment.', 'level': 'INFO'})}\n\n"
            yield "data: [DONE]\n\n"
            return

        out_log_path, source, nginx_paths = resolve_log_source()
        if out_log_path is None:
            logger.error("live website log stream could not resolve log source deployment_id=%s", deployment_id)
            yield f"data: {json.dumps({'message': '[System] No log source could be resolved for this website.', 'level': 'ERROR'})}\n\n"
            yield "data: [DONE]\n\n"
            return

        source_label = "Nginx access" if source == "nginx" else "PM2 stdout"
        yield f"data: {json.dumps({'message': f'[System] Process name: {process_name}', 'level': 'INFO'})}\n\n"
        yield f"data: {json.dumps({'message': f'[System] Checked nginx access log: /var/log/nginx/{process_name}-access.log', 'level': 'INFO'})}\n\n"
        yield f"data: {json.dumps({'message': f'[System] Subscribing to live {source_label} logs: {out_log_path}', 'level': 'INFO'})}\n\n"

        if not out_log_path.exists():
            searched = ", ".join(str(path) for path in nginx_paths) or "none"
            logger.warning(
                "live website log stream selected path missing deployment_id=%s process_name=%s source=%s path=%s",
                deployment_id,
                process_name,
                source,
                out_log_path,
            )
            yield f"data: {json.dumps({'message': f'[System] No nginx access log found in candidates: {searched}. Falling back to PM2 log: {out_log_path}', 'level': 'WARNING'})}\n\n"

        # Read last 50 lines first
        history_lines = []
        if out_log_path.exists():
            try:
                with open(out_log_path, "r", encoding="utf-8", errors="ignore") as f:
                    history_lines = f.readlines()[-50:]
                logger.info(
                    "live website log stream loaded history deployment_id=%s process_name=%s source=%s path=%s lines=%s",
                    deployment_id,
                    process_name,
                    source,
                    out_log_path,
                    len(history_lines),
                )
            except Exception as e:
                logger.exception(
                    "live website log stream failed reading history deployment_id=%s process_name=%s path=%s",
                    deployment_id,
                    process_name,
                    out_log_path,
                )
                yield f"data: {json.dumps({'message': f'[System] Error reading log file: {str(e)}', 'level': 'ERROR'})}\n\n"

        for line in history_lines:
            yield f"data: {json.dumps({'message': line.rstrip(), 'level': 'INFO'})}\n\n"

        # Stream new lines
        last_size = out_log_path.stat().st_size if out_log_path.exists() else 0
        while True:
            if out_log_path.exists():
                try:
                    current_size = out_log_path.stat().st_size
                    if current_size > last_size:
                        with open(out_log_path, "r", encoding="utf-8", errors="ignore") as f:
                            f.seek(last_size)
                            new_data = f.read()
                            for line in new_data.splitlines():
                                yield f"data: {json.dumps({'message': line, 'level': 'INFO'})}\n\n"
                        last_size = current_size
                except Exception:
                    logger.exception(
                        "live website log stream failed tailing deployment_id=%s process_name=%s path=%s",
                        deployment_id,
                        process_name,
                        out_log_path,
                    )
            await asyncio.sleep(1.0)

    return StreamingResponse(
        log_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
