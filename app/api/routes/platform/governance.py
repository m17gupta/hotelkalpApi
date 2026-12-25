from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.services import governance_registry

router = APIRouter(prefix="/governance", tags=["platform-governance"])


class CommercialSampleScope(BaseModel):
    tenant_slugs: list[str] = Field(default_factory=list, max_length=100)


@router.get("/assets")
def assets(session: SessionContext = Depends(require_permission("governance.registry.read")),
           db: Session = Depends(get_db_session)):
    del session
    rows = governance_registry.inventory(db)
    return {"summary": {"total": len(rows), "active": sum(row["lifecycle"] == "active" for row in rows),
                        "drifted": sum(row["drift"] != "current" for row in rows),
                        "neverApplied": sum(row["lastAppliedAt"] is None for row in rows),
                        "cleanupCandidates": sum(row["lifecycle"] == "ready_to_archive" for row in rows)}, "assets": rows}


@router.post("/commercial-samples/preview")
def preview(payload: CommercialSampleScope,
            session: SessionContext = Depends(require_permission("governance.registry.read")),
            db: Session = Depends(get_db_session)):
    del session
    return {"businesses": governance_registry.preview_commercial(db, payload.tenant_slugs or None)}


@router.post("/commercial-samples/apply")
def apply(payload: CommercialSampleScope,
          session: SessionContext = Depends(require_permission("governance.registry.manage")),
          settings: Settings = Depends(get_settings), db: Session = Depends(get_db_session)):
    try:
        return governance_registry.apply_commercial(
            db, environment=settings.env, actor_user_id=str(session.user_id), tenant_slugs=payload.tenant_slugs or None)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
