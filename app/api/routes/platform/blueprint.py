from typing import Any
from fastapi import APIRouter, Depends, HTTPException, Body, status
from app.core.authz import require_permission
from app.core.security import SessionContext, get_current_session
from app.db.mongo import RuntimeDocumentStore, get_runtime_document_store
from app.services.errors import NotFoundError
from app.services.platform import get_business_blueprint, put_business_blueprint

router = APIRouter()

BLUEPRINT_GOVERNANCE_ROLES = {
    "platform_owner",
    "platform_founder",
    "platform_admin",
    "super_admin",
    "agency",
    "agency_admin",
    "tenant_owner",
    "tenant_admin",
    "business_admin",
    "store_owner",
    "admin",
}
BLUEPRINT_GOVERNANCE_FIELDS = {
    "enabled_modules",
    "admin_navigation_order",
}


def _preserve_navigation_governance(
    payload: dict[str, Any],
    *,
    existing_document: dict[str, Any],
) -> dict[str, Any]:
    incoming_wrapper = dict(payload)
    incoming_payload = (
        dict(payload["payload"])
        if isinstance(payload.get("payload"), dict)
        else dict(payload)
    )
    existing_payload = (
        existing_document.get("payload")
        if isinstance(existing_document.get("payload"), dict)
        else {}
    )
    for field in BLUEPRINT_GOVERNANCE_FIELDS:
        if field in existing_payload:
            incoming_payload[field] = existing_payload[field]
        else:
            incoming_payload.pop(field, None)
    if isinstance(payload.get("payload"), dict):
        incoming_wrapper["payload"] = incoming_payload
        return incoming_wrapper
    return incoming_payload


import time

_BLUEPRINT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_BLUEPRINT_CACHE_TTL = 120.0  # 2 minutes TTL


def invalidate_blueprint_cache(database_name: str | None = None) -> None:
    if not database_name:
        _BLUEPRINT_CACHE.clear()
        return
    prefix = f"{database_name}:"
    keys_to_del = [k for k in _BLUEPRINT_CACHE if k.startswith(prefix)]
    for k in keys_to_del:
        _BLUEPRINT_CACHE.pop(k, None)


@router.get("/business-blueprint")
def business_blueprint_get(
    session: SessionContext = Depends(get_current_session),
    store: RuntimeDocumentStore = Depends(get_runtime_document_store),
):
    try:
        cache_key = f"{session.tenant_db_name}:{session.tenant_id}:{session.tenant_slug}"
        now = time.time()
        if cache_key in _BLUEPRINT_CACHE:
            ts, cached_data = _BLUEPRINT_CACHE[cache_key]
            if now - ts < _BLUEPRINT_CACHE_TTL:
                return {
                    "message": "Business blueprint retrieved successfully",
                    "success": True,
                    "data": cached_data,
                }

        business_blueprint = get_business_blueprint(
            store, tenant_id=session.tenant_id, tenant_slug=session.tenant_slug, database_name=session.tenant_db_name,
        )
        _BLUEPRINT_CACHE[cache_key] = (now, business_blueprint)
        return {"message": "Business blueprint retrieved successfully", "success": True, "data": business_blueprint}
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@router.put("/business-blueprint")
def business_blueprint_put(
    payload: dict[str, Any] = Body(...),
    session: SessionContext = Depends(require_permission("publishing.blueprints.manage")),
    store: RuntimeDocumentStore = Depends(get_runtime_document_store),
):
    try:
        if session.role.strip().lower() not in BLUEPRINT_GOVERNANCE_ROLES:
            existing_document = get_business_blueprint(
                store,
                tenant_id=session.tenant_id, tenant_slug=session.tenant_slug,
                database_name=session.tenant_db_name,
            )
            payload = _preserve_navigation_governance(
                payload,
                existing_document=existing_document,
            )
        result = put_business_blueprint(
            store, tenant_id=str(session.tenant_id), tenant_slug=str(session.tenant_slug),
            actor_id=str(session.user_id), database_name=session.tenant_db_name, payload=payload,
            authority_session=session,
        )
        invalidate_blueprint_cache(session.tenant_db_name)
        return {"message": "Business blueprint updated successfully", "success": True, "data": result}
    except HTTPException:
        raise
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
