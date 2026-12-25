from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.services.platform_readiness import build_platform_readiness


router = APIRouter(prefix="/readiness", tags=["platform readiness"])
PLATFORM_READINESS_ROLES = {"super_admin", "platform_owner", "platform_admin"}


def _require_platform_readiness_actor(
    session: SessionContext = Depends(get_current_session),
) -> SessionContext:
    if not session.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    if "platform.readiness.read" not in (session.permissions or []) and session.role not in PLATFORM_READINESS_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Platform readiness access denied.")
    return session


@router.get("")
def platform_readiness(
    include_sample: bool = Query(default=True),
    _: SessionContext = Depends(_require_platform_readiness_actor),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    return build_platform_readiness(db, settings, include_sample=include_sample)
