from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session
from app.core.config import Settings, get_settings
from app.core.security import SessionContext, get_current_session
from app.services.identity_access import authorize_user_creation
from app.db.session import get_db_session
from app.schemas.requests import RegisterRequest
from app.schemas.responses import RegisterResponse
from app.services.auth import (
    authenticate_user, create_user, update_user, get_user_permissions,
)
from app.repositories.platform import create_audit_event, enqueue_outbox_event

router = APIRouter(tags=["auth - Register"])


@router.post("/register", response_model=RegisterResponse, summary="Register a new user")
def register(
    payload: RegisterRequest,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    session: SessionContext = Depends(get_current_session),
) -> RegisterResponse:
    from app.api.routes.auth.users import _serialize_user_session

    payload = authorize_user_creation(db, session, payload)
    user = create_user(db, payload)
    create_audit_event(
        db, tenant_id=user.tenant_id, actor_user_id=session.user_id or user.id,
        action="auth.register", subject_type="user", subject_id=user.id,
        description=f"User registered: {user.email}",
    )
    permissions = get_user_permissions(db, user.id, tenant_id=user.tenant_id, agency_id=user.agency_id)
    session_payload = _serialize_user_session(db, user, permissions=permissions)
    enqueue_outbox_event(
        db, tenant_id=user.tenant_id, aggregate_id=user.id,
        event_name="user.created",
        payload_json={"user_id": str(user.id), "email": user.email},
    )
    db.commit()
    return RegisterResponse(
        access_token="",
        expires_at="",
        session=session_payload,
    )
