from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.security import SessionContext, get_current_session
from app.db.models import TenantModel
from app.db.session import get_db_session
from app.services.access_control import explain_access_decision

router = APIRouter(tags=["auth - Profile"])


@router.get("/access-decision")
def get_access_decision(
    permission: str = Query(min_length=1, max_length=120),
    session: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db_session),
) -> dict[str, object]:
    """Explain one registered permission for the current authenticated scope."""

    verticals: tuple[str, ...] = ()
    if session.tenant_id and session.tenant_id != "platform_control":
        tenant = db.get(TenantModel, session.tenant_id)
        raw_verticals = tenant.vertical_packs if tenant else None
        values = raw_verticals if isinstance(raw_verticals, list) else [raw_verticals]
        verticals = tuple(str(value) for value in values if value)

    return explain_access_decision(
        session,
        permission,
        tenant_verticals=verticals,
    )
