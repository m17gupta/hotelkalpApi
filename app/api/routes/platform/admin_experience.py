from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.services.admin_experience import (
    archetype_catalog,
    assignment_history,
    assign_profile,
    create_profile_revision,
    list_profiles,
    publish_profile,
    resolved_tenant_experience,
    rollback_assignment,
)
from app.services.admin_route_manifest import route_manifest_projection
from app.services.errors import ConflictError, ValidationError
from app.services.platform_configuration import admin_experience_activation_gate


router = APIRouter(prefix="/admin-experience", tags=["admin experience"])
PLATFORM_ROLES = {"super_admin", "platform_owner", "platform_admin"}


class CreateProfileRequest(BaseModel):
    profileKey: str = Field(min_length=3, max_length=120)
    expectedVersion: int = Field(default=0, ge=0)
    name: str = Field(min_length=2, max_length=255)
    archetype: Literal[
        "admin_only",
        "admin_plus_storefront",
        "studio_plus_storefront",
        "service_console",
        "multi_site_shared_admin",
    ]
    vertical: str = Field(default="custom", min_length=2, max_length=64)
    studioMode: Literal["required", "optional", "disabled"]
    adminSurfaceMode: Literal["embedded", "dedicated", "selectable"] = "embedded"
    whiteLabel: dict[str, bool] = Field(
        default_factory=lambda: {
            "inheritFrontBrand": True,
            "allowOverrides": True,
        }
    )
    shellTemplate: Literal["command", "workspace", "compact", "editorial"] = "command"
    capabilityFlags: list[str] = Field(default_factory=list)
    themeTokens: dict[str, Any] = Field(default_factory=dict)
    sidebarRegistry: list[dict[str, Any]]
    rolePolicy: dict[str, Any] = Field(default_factory=dict)
    layoutContract: dict[str, Any] = Field(default_factory=dict)


class AssignProfileRequest(BaseModel):
    profileId: str = Field(min_length=1, max_length=36)


def _platform_actor(
    session: SessionContext = Depends(get_current_session),
) -> SessionContext:
    if not session.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    if "platform.registry.read" not in (session.permissions or []) and session.role not in PLATFORM_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Platform Admin experience access denied.")
    return session


@router.get("/archetypes")
def project_archetypes(_: SessionContext = Depends(_platform_actor)):
    return archetype_catalog()


@router.get("/route-manifest")
def admin_route_manifest(_: SessionContext = Depends(_platform_actor)):
    return route_manifest_projection()


@router.get("/assignment-readiness")
def assignment_readiness(
    _: SessionContext = Depends(_platform_actor),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    return admin_experience_activation_gate(db, settings)


@router.get("/profiles")
def profiles(
    _: SessionContext = Depends(_platform_actor),
    db: Session = Depends(get_db_session),
):
    return {"items": list_profiles(db)}


@router.post("/profiles", status_code=status.HTTP_201_CREATED)
def profile_create(
    payload: CreateProfileRequest,
    session: SessionContext = Depends(_platform_actor),
    db: Session = Depends(get_db_session),
):
    try:
        return create_profile_revision(
            db,
            payload=payload.model_dump(),
            expected_version=payload.expectedVersion,
            actor_user_id=session.user_id or "anonymous",
        )
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/profiles/{profile_id}/publish")
def profile_publish(
    profile_id: str,
    session: SessionContext = Depends(_platform_actor),
    db: Session = Depends(get_db_session),
):
    try:
        return publish_profile(
            db,
            profile_id=profile_id,
            actor_user_id=session.user_id or "anonymous",
        )
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.put("/tenants/{tenant_id}")
def tenant_profile_assign(
    tenant_id: str,
    payload: AssignProfileRequest,
    session: SessionContext = Depends(_platform_actor),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return assign_profile(
            db,
            tenant_id=tenant_id,
            profile_id=payload.profileId,
            actor_user_id=session.user_id or "anonymous",
            settings=settings,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/tenants/{tenant_id}")
def tenant_profile_resolved(
    tenant_id: str,
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
):
    if not session.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    if session.role not in PLATFORM_ROLES and session.tenant_id != tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin experience access denied.")
    try:
        return resolved_tenant_experience(db, tenant_id=tenant_id)
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/tenants/{tenant_id}/history")
def tenant_profile_history(
    tenant_id: str,
    _: SessionContext = Depends(_platform_actor),
    db: Session = Depends(get_db_session),
):
    try:
        return {"items": assignment_history(db, tenant_id=tenant_id)}
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/tenants/{tenant_id}/rollback")
def tenant_profile_rollback(
    tenant_id: str,
    session: SessionContext = Depends(_platform_actor),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return rollback_assignment(
            db,
            tenant_id=tenant_id,
            actor_user_id=session.user_id or "anonymous",
            settings=settings,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
