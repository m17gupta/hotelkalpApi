from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.modules.ai_dashboard.services.auth_service import get_current_auth_context
from app.modules.ai_dashboard.services.kalpbodh_service import KalpBodhService, get_kalpbodh_service

router = APIRouter(prefix="/api/kalpbodh", tags=["KalpBodh"])


class CreateSessionRequest(BaseModel):
    tenant_id: Optional[str] = None
    title: Optional[str] = Field(default=None, max_length=200)
    route_context: Optional[str] = Field(default=None, max_length=200)
    tags: list[str] = Field(default_factory=list)
    context_tags: list[str] = Field(default_factory=list)
    session_ttl_days: Optional[int] = Field(default=None, ge=1, le=30)


class RespondRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    tenant_id: Optional[str] = None
    session_id: Optional[str] = None
    route_context: Optional[str] = Field(default=None, max_length=200)


@router.get("/bootstrap")
async def bootstrap(
    tenant_id: str | None = Query(None),
    route_context: str | None = Query(None),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: KalpBodhService = Depends(get_kalpbodh_service),
):
    try:
        return await service.bootstrap(
            tenant_id=tenant_id,
            route_context=route_context,
            auth_context=auth_context,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/sessions")
async def list_sessions(
    tenant_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    skip: int = Query(0, ge=0),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: KalpBodhService = Depends(get_kalpbodh_service),
):
    try:
        return await service.list_sessions(
            tenant_id=tenant_id,
            auth_context=auth_context,
            limit=limit,
            skip=skip,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/sessions")
async def create_session(
    payload: CreateSessionRequest,
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: KalpBodhService = Depends(get_kalpbodh_service),
):
    try:
        return await service.create_session(
            tenant_id=payload.tenant_id,
            title=payload.title,
            route_context=payload.route_context,
            tags=payload.tags,
            context_tags=payload.context_tags,
            session_ttl_days=payload.session_ttl_days,
            auth_context=auth_context,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/sessions/{session_id}/messages")
async def list_messages(
    session_id: str,
    tenant_id: str | None = Query(None),
    limit: int = Query(300, ge=1, le=2000),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: KalpBodhService = Depends(get_kalpbodh_service),
):
    try:
        return await service.list_messages(
            tenant_id=tenant_id,
            session_id=session_id,
            auth_context=auth_context,
            limit=limit,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/respond")
async def respond(
    payload: RespondRequest,
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: KalpBodhService = Depends(get_kalpbodh_service),
):
    try:
        return await service.respond(
            tenant_id=payload.tenant_id,
            session_id=payload.session_id,
            message=payload.message,
            route_context=payload.route_context,
            auth_context=auth_context,
            persist=True,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/usage")
async def usage(
    tenant_id: str | None = Query(None),
    days: int = Query(7, ge=1, le=30),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: KalpBodhService = Depends(get_kalpbodh_service),
):
    try:
        return await service.usage_summary(
            tenant_id=tenant_id,
            auth_context=auth_context,
            days=days,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
