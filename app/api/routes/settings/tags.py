from app.api.routes._common import _raise_http_error
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.schemas.requests import TagUpdateRequest
from app.services.errors import NotFoundError
from app.services.tags import delete_tags, put_tags, remove_tag, edit_tag
from app.repositories import platform as platform_repository

router = APIRouter()


class SingleTagUpdateRequest(BaseModel):
    slug: str


def _resolve_tenant_context(db, session):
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


@router.put("/tag")
async def update_tags(
    payload: TagUpdateRequest,
    session: SessionContext = Depends(_require_permission("publishing.blueprints.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant_slug, database_name = _resolve_tenant_context(db, session)
        result = await put_tags(tenant_slug=tenant_slug, database_name=database_name, tags=payload.tags)
        return {"data": result, "success": True}
    except Exception as exc:
        _raise_http_error(exc)


@router.put("/tag/{tag_value}")
async def update_single_tag(
    tag_value: str,
    payload: SingleTagUpdateRequest,
    session: SessionContext = Depends(_require_permission("publishing.blueprints.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant_slug, database_name = _resolve_tenant_context(db, session)
        result = await edit_tag(
            tenant_slug=tenant_slug, database_name=database_name,
            old_tag=tag_value, new_tag=payload.slug,
        )
        return {"data": result, "success": True}
    except Exception as exc:
        _raise_http_error(exc)


@router.delete("/tag/{tag_value}")
async def remove_single_tag(
    tag_value: str,
    session: SessionContext = Depends(_require_permission("publishing.blueprints.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant_slug, database_name = _resolve_tenant_context(db, session)
        remaining = await remove_tag(tenant_slug=tenant_slug, database_name=database_name, tag=tag_value)
        return {"success": True, "data": remaining}
    except Exception as exc:
        _raise_http_error(exc)


@router.delete("/tag")
async def remove_all_tags(
    session: SessionContext = Depends(_require_permission("publishing.blueprints.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant_slug, database_name = _resolve_tenant_context(db, session)
        await delete_tags(tenant_slug=tenant_slug, database_name=database_name)
        return {"success": True}
    except Exception as exc:
        _raise_http_error(exc)
