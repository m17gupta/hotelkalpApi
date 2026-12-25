from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.services.errors import NotFoundError
from app.services.platform import get_registry_snapshot
from app.services.infrastructure import get_storage_topology

router = APIRouter()


@router.get("/registry")
def registry(
    session: SessionContext = Depends(require_permission("platform.registry.read")),
    db: Session = Depends(get_db_session),
):
    try:
        return get_registry_snapshot(db, tenant_slug=session.tenant_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/storage-topology")
def storage_topology(
    _: SessionContext = Depends(require_permission("platform.registry.read")),
    settings: Settings = Depends(get_settings),
):
    return get_storage_topology(settings)
