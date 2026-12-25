from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.services.errors import ConflictError, ValidationError
from app.services.platform_configuration import (
    list_platform_configuration,
    stage_platform_configuration,
    validate_platform_configuration,
    deploy_platform_configuration,
    restart_platform_server,
)
from app.services.environment_governance import environment_governance_projection


router = APIRouter(prefix="/configuration", tags=["platform configuration"])
PLATFORM_CONFIGURATION_ROLES = {"super_admin", "platform_owner", "platform_admin"}


class StageConfigurationRequest(BaseModel):
    value: str = Field(min_length=1, max_length=8192)
    expectedVersion: int = Field(default=0, ge=0)


def _require_platform_configuration_actor(
    session: SessionContext = Depends(get_current_session),
) -> SessionContext:
    if not session.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    if (
        "platform.settings.manage" not in (session.permissions or [])
        and session.role not in PLATFORM_CONFIGURATION_ROLES
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Platform configuration access denied.")
    return session


@router.get("")
def configuration_list(
    _: SessionContext = Depends(_require_platform_configuration_actor),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    return list_platform_configuration(db, settings)


@router.get("/environment-governance")
def configuration_environment_governance(
    _: SessionContext = Depends(_require_platform_configuration_actor),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    return environment_governance_projection(db=db, settings=settings)


@router.put("/{key}")
def configuration_stage(
    key: str,
    payload: StageConfigurationRequest,
    session: SessionContext = Depends(_require_platform_configuration_actor),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return stage_platform_configuration(
            db,
            settings,
            key=key,
            value=payload.value,
            expected_version=payload.expectedVersion,
            actor_user_id=session.user_id or "anonymous",
        )
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/{key}/validate")
def configuration_validate(
    key: str,
    session: SessionContext = Depends(_require_platform_configuration_actor),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return validate_platform_configuration(
            db,
            settings,
            key=key,
            actor_user_id=session.user_id or "anonymous",
        )
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/activation-requests")
@router.post("/deploy", include_in_schema=False)
def configuration_activation_request(
    session: SessionContext = Depends(_require_platform_configuration_actor),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return deploy_platform_configuration(
            db,
            settings,
            actor_user_id=session.user_id or "anonymous",
        )
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/restart")
def configuration_restart(
    session: SessionContext = Depends(_require_platform_configuration_actor),
    settings: Settings = Depends(get_settings),
):
    try:
        return restart_platform_server(settings)
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
