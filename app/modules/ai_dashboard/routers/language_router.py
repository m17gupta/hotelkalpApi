from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.modules.ai_dashboard.services.auth_service import require_platform_admin
from app.modules.ai_dashboard.services.language_service import LanguageService, get_language_service

router = APIRouter(prefix="/api/admin/languages", tags=["Language Management"])


class LanguageUpsertRequest(BaseModel):
    code: str = Field(..., min_length=2, max_length=20)
    label: str = Field(..., min_length=2, max_length=100)
    native_label: str | None = Field(default=None, max_length=120)
    status: str = Field(default="active")
    bundled: bool = Field(default=False)
    is_default: bool = Field(default=False)


@router.get("")
async def list_languages(
    include_inactive: bool = Query(True),
    _admin: dict = Depends(require_platform_admin),
    service: LanguageService = Depends(get_language_service),
):
    rows = await service.list_languages(include_inactive=include_inactive)
    return {"count": len(rows), "items": rows}


@router.post("")
async def upsert_language(
    payload: LanguageUpsertRequest,
    admin_context: dict = Depends(require_platform_admin),
    service: LanguageService = Depends(get_language_service),
):
    try:
        row = await service.upsert_language(
            code=payload.code,
            label=payload.label,
            native_label=payload.native_label,
            status=payload.status,
            bundled=payload.bundled,
            is_default=payload.is_default,
            updated_by=str(admin_context.get("username") or "system"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "ok", "language": row}


@router.post("/{code}/activate")
async def activate_language(
    code: str,
    admin_context: dict = Depends(require_platform_admin),
    service: LanguageService = Depends(get_language_service),
):
    try:
        row = await service.set_status(
            code=code,
            status="active",
            updated_by=str(admin_context.get("username") or "system"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not row:
        raise HTTPException(status_code=404, detail="Language not found")
    return {"status": "ok", "language": row}


@router.post("/{code}/deactivate")
async def deactivate_language(
    code: str,
    admin_context: dict = Depends(require_platform_admin),
    service: LanguageService = Depends(get_language_service),
):
    try:
        row = await service.set_status(
            code=code,
            status="inactive",
            updated_by=str(admin_context.get("username") or "system"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not row:
        raise HTTPException(status_code=404, detail="Language not found")
    return {"status": "ok", "language": row}


@router.post("/{code}/default")
async def set_default_language(
    code: str,
    admin_context: dict = Depends(require_platform_admin),
    service: LanguageService = Depends(get_language_service),
):
    try:
        row = await service.set_default(
            code=code,
            updated_by=str(admin_context.get("username") or "system"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not row:
        raise HTTPException(status_code=404, detail="Language not found")
    return {"status": "ok", "language": row}


@router.get("/public")
async def list_public_languages(
    service: LanguageService = Depends(get_language_service),
):
    rows = await service.list_languages(include_inactive=False)
    default_row = await service.get_default_language()
    return {
        "count": len(rows),
        "items": rows,
        "default": default_row.get("code") if default_row else "en",
    }
