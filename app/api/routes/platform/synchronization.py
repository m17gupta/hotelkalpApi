from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.schemas.synchronization import IngestAdaptDiagnosisRequest, IngestAdaptReportRequest, RunSynchronizationRequest
from app.services.errors import ConflictError, NotFoundError
from app.services.synchronization import (
    get_synchronization,
    ingest_adapt_report,
    ingest_adapt_diagnosis,
    run_synchronization,
)
from app.services.sync_scope import resolve_authorized_tenant


router = APIRouter()


@router.get("/tenants/{tenant_slug_or_id}/synchronization")
def synchronization_status(
    tenant_slug_or_id: str,
    session: SessionContext = Depends(require_permission("sync.connections.read")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant = resolve_authorized_tenant(db, session, tenant_slug_or_id)
        return {"data": get_synchronization(db, tenant_slug_or_id=str(tenant.id))}
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/tenants/{tenant_slug_or_id}/synchronization/jobs")
def synchronization_run(
    tenant_slug_or_id: str,
    payload: RunSynchronizationRequest,
    session: SessionContext = Depends(require_permission("sync.runs.execute")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        tenant = resolve_authorized_tenant(db, session, tenant_slug_or_id)
        job, deduplicated = run_synchronization(
            db,
            settings,
            tenant_slug_or_id=str(tenant.id),
            actor_user_id=session.user_id or "system",
            idempotency_key=payload.idempotency_key,
            mode=payload.mode,
        )
        return {"data": job, "deduplicated": deduplicated}
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/tenants/{tenant_slug_or_id}/synchronization/adapt-reports")
def synchronization_adapt_report(
    tenant_slug_or_id: str,
    payload: IngestAdaptReportRequest,
    session: SessionContext = Depends(require_permission("sync.connections.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant = resolve_authorized_tenant(db, session, tenant_slug_or_id)
        report, deduplicated = ingest_adapt_report(
            db,
            tenant_slug_or_id=str(tenant.id),
            actor_user_id=session.user_id or "system",
            payload=payload.model_dump(),
        )
        return {"data": report, "deduplicated": deduplicated}
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/tenants/{tenant_slug_or_id}/synchronization/adapt-diagnoses")
def synchronization_adapt_diagnosis(
    tenant_slug_or_id: str,
    payload: IngestAdaptDiagnosisRequest,
    session: SessionContext = Depends(require_permission("sync.connections.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        tenant = resolve_authorized_tenant(db, session, tenant_slug_or_id)
        diagnosis, deduplicated = ingest_adapt_diagnosis(
            db,
            tenant_slug_or_id=str(tenant.id),
            actor_user_id=session.user_id or "system",
            payload=payload.model_dump(),
        )
        return {"data": diagnosis, "deduplicated": deduplicated}
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
