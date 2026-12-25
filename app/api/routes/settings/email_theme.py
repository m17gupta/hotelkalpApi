from app.api.routes._common import _raise_http_error
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.schemas.requests import EmailThemeConfigRequest
from app.services.email_theme import get_email_theme_for_tenant, update_email_theme_for_tenant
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


@router.get("/email-theme")
async def get_email_theme(
    session: SessionContext = Depends(_require_permission("publishing.blueprints.read")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant_slug, database_name = _resolve_tenant_context(db, session)
        data = await get_email_theme_for_tenant(tenant_slug=tenant_slug, database_name=database_name)
        return {"data": data, "success": True}
    except Exception as exc:
        _raise_http_error(exc)


@router.put("/email-theme")
async def update_email_theme(
    payload: EmailThemeConfigRequest,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
):
    try:
        tenant_slug, database_name = _resolve_tenant_context(db, session)
        data = await update_email_theme_for_tenant(
            database_name=database_name,
            theme_payload=payload.model_dump(exclude_none=True), actor_email=session.email,
        )
        return {"data": data, "success": True}
    except Exception as exc:
        _raise_http_error(exc)
