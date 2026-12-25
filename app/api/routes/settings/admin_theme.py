from app.api.routes._common import _raise_http_error
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.schemas.requests import AdminThemeConfigRequest
from app.services.admin_theme import get_admin_theme_for_tenant, update_admin_theme_for_tenant
from app.services.errors import NotFoundError
from app.repositories import platform as platform_repository

router = APIRouter()


def _resolve_tenant_context(db: Session, session: SessionContext) -> tuple[str, str | None]:
    tenant_value = session.tenant_id or ""
    tenant = (
        platform_repository.get_tenant_by_slug(db, tenant_value)
        or platform_repository.get_tenant_by_id(db, tenant_value)
    )
    if tenant is None:
        return tenant_value, session.tenant_db_name
    return tenant.slug, tenant.mongo_db_name or session.tenant_db_name



def _require_permission(permission: str):
    from app.core.authz import require_permission as _rp
    return _rp(permission)


@router.get("/admin-theme")
async def get_admin_theme(
    session: SessionContext = Depends(_require_permission("publishing.blueprints.read")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant_slug, database_name = await run_in_threadpool(_resolve_tenant_context, db, session)
        return await get_admin_theme_for_tenant(tenant_slug=tenant_slug, database_name=database_name)
    except Exception as exc:
        _raise_http_error(exc)


@router.put("/admin-theme")
async def update_admin_theme(
    payload: AdminThemeConfigRequest,
    session: SessionContext = Depends(_require_permission("publishing.blueprints.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant_slug, database_name = await run_in_threadpool(_resolve_tenant_context, db, session)
        return await update_admin_theme_for_tenant(
            tenant_slug=tenant_slug, database_name=database_name,
            theme_payload=payload.model_dump(exclude_none=True), actor_email=session.email,
        )
    except Exception as exc:
        _raise_http_error(exc)
