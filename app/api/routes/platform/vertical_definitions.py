from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.schemas.vertical_definition import (
    CreateVerticalDefinitionRequest,
    ReviseVerticalDefinitionRequest,
    TransitionVerticalDefinitionRequest,
)
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.vertical_definitions import (
    build_adapt_context,
    create_vertical_definition,
    get_vertical_definition,
    list_vertical_definitions,
    revise_vertical_definition,
    taxonomy_catalog,
    transition_vertical_definition,
)
from app.services.built_in_verticals import built_in_vertical_candidate_catalog


router = APIRouter(prefix="/vertical-definitions", tags=["platform vertical definitions"])


def _raise(exc: Exception) -> None:
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ConflictError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if isinstance(exc, ValidationError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    raise exc


@router.get("/taxonomy")
def vertical_taxonomy(
    _: SessionContext = Depends(require_permission("platform.verticals.read")),
):
    return taxonomy_catalog()


@router.get("/built-in-candidates")
def vertical_built_in_candidates(
    _: SessionContext = Depends(require_permission("platform.verticals.read")),
):
    return built_in_vertical_candidate_catalog()


@router.get("")
def verticals_list(
    _: SessionContext = Depends(require_permission("platform.verticals.read")),
    db: Session = Depends(get_db_session),
):
    return {"items": list_vertical_definitions(db)}


@router.post("", status_code=status.HTTP_201_CREATED)
def vertical_create(
    payload: CreateVerticalDefinitionRequest,
    session: SessionContext = Depends(require_permission("platform.verticals.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return create_vertical_definition(
            db,
            definition=payload.definition,
            actor_user_id=session.user_id or "platform",
            change_summary=payload.changeSummary,
        )
    except Exception as exc:
        _raise(exc)


@router.get("/{vertical_key}")
def vertical_read(
    vertical_key: str,
    _: SessionContext = Depends(require_permission("platform.verticals.read")),
    db: Session = Depends(get_db_session),
):
    try:
        return get_vertical_definition(db, vertical_key=vertical_key)
    except Exception as exc:
        _raise(exc)


@router.put("/{vertical_key}")
def vertical_revise(
    vertical_key: str,
    payload: ReviseVerticalDefinitionRequest,
    session: SessionContext = Depends(require_permission("platform.verticals.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return revise_vertical_definition(
            db,
            vertical_key=vertical_key,
            expected_version=payload.expectedVersion,
            definition=payload.definition,
            actor_user_id=session.user_id or "platform",
            change_summary=payload.changeSummary,
        )
    except Exception as exc:
        _raise(exc)


@router.get("/{vertical_key}/adapt-context")
def vertical_adapt_context(
    vertical_key: str,
    _: SessionContext = Depends(require_permission("platform.verticals.read")),
    db: Session = Depends(get_db_session),
):
    try:
        vertical = get_vertical_definition(db, vertical_key=vertical_key)
        from app.schemas.vertical_definition import VerticalDefinitionDraft

        return build_adapt_context(VerticalDefinitionDraft.model_validate(vertical["definition"]))
    except Exception as exc:
        _raise(exc)


@router.post("/{vertical_key}/transition")
def vertical_transition(
    vertical_key: str,
    payload: TransitionVerticalDefinitionRequest,
    session: SessionContext = Depends(require_permission("platform.verticals.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        return transition_vertical_definition(
            db,
            vertical_key=vertical_key,
            expected_version=payload.expectedVersion,
            target_status=payload.targetStatus,
            adapt_artifact_ids=[str(item) for item in payload.adaptArtifactIds],
            actor_user_id=session.user_id or "platform",
            change_summary=payload.changeSummary,
        )
    except Exception as exc:
        _raise(exc)
