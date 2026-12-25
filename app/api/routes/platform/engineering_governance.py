from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.services.engineering_governance import build_engineering_governance
from app.services.prompt_playground import build_prompt_playground


router = APIRouter(prefix="/engineering-governance", tags=["engineering governance"])
PLATFORM_ROLES = {"super_admin", "platform_owner", "platform_admin"}
PROMPT_PLAYGROUND_ROLES = PLATFORM_ROLES | {
    "developer", "designer", "reviewer", "qa", "security_privacy", "operations"
}


def require_engineering_governance_actor(
    session: SessionContext = Depends(get_current_session),
) -> SessionContext:
    if not session.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    if session.role not in PLATFORM_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Engineering governance access denied.")
    return session


@router.get("")
def engineering_governance(
    _: SessionContext = Depends(require_engineering_governance_actor),
    db: Session = Depends(get_db_session),
):
    return build_engineering_governance(db)


def require_prompt_playground_actor(
    session: SessionContext = Depends(get_current_session),
) -> SessionContext:
    if not session.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    if session.role not in PROMPT_PLAYGROUND_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Prompt Playground access denied.")
    return session


@router.get("/prompt-playground")
def prompt_playground(
    _: SessionContext = Depends(require_prompt_playground_actor),
):
    return build_prompt_playground()
