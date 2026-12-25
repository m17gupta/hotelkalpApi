from datetime import UTC, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.routes.auth.users import _serialize_user_session
from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.security import SessionContext, create_access_token
from app.db.session import get_db_session
from app.schemas.responses import LoginResponse
from app.services.auth import get_user_permissions
from app.services import business_workspace_otp as service

router = APIRouter(prefix="/business-workspace", tags=["auth - Business Workspace"])

class RequestCode(BaseModel):
    tenantSlug: str | None = Field(default=None, min_length=2, max_length=120)
    email: str = Field(min_length=3, max_length=255)

class VerifyCode(BaseModel):
    challengeId: str = Field(min_length=20, max_length=64)
    code: str = Field(pattern=r"^\d{6}$")

class RecipientWrite(BaseModel):
    id: str | None = None
    email: str = Field(min_length=3, max_length=255)
    label: str | None = Field(default=None, max_length=120)
    active: bool = True

def _error(exc: Exception):
    if isinstance(exc, RuntimeError): raise HTTPException(status_code=503 if "configured" in str(exc) or "delivered" in str(exc) else 429, detail=str(exc)) from exc
    raise HTTPException(status_code=400, detail=str(exc)) from exc

@router.post("/request-code", status_code=status.HTTP_202_ACCEPTED)
def request_code(payload: RequestCode, db: Session = Depends(get_db_session), settings: Settings = Depends(get_settings)):
    try:
        res = service.request_code(db, settings=settings, tenant_slug=payload.tenantSlug, requested_email=payload.email)
        return res
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        _error(exc)

@router.post("/verify-code", response_model=LoginResponse)
def verify_code(payload: VerifyCode, response: Response, db: Session = Depends(get_db_session), settings: Settings = Depends(get_settings)):
    try:
        user, tenant = service.verify_code(db, settings=settings, challenge_id=payload.challengeId, code=payload.code)
    except (ValueError, LookupError) as exc:
        _error(exc)
    permissions = get_user_permissions(db, user.id, tenant.id, tenant.agency_id)
    expires_at = datetime.now(tz=UTC) + timedelta(hours=2)
    token = create_access_token(id=user.id, email=user.email, tenant_id=tenant.id, agency_id=tenant.agency_id, role=user.role, permissions=permissions, access_surface="business_canvas", settings=settings, password_hash=user.hashed_password, expires_delta=timedelta(hours=2))
    session_payload = _serialize_user_session(db, user, tenant_id=tenant.id, permissions=permissions).model_copy(update={"accessSurface":"business_canvas"})
    response.set_cookie("auth_token", token, httponly=True, secure=settings.env not in {"development", "test", "testing"}, samesite="lax", max_age=7200, path="/")
    return LoginResponse(access_token=token, expires_at=expires_at.isoformat(), session=session_payload)

@router.get("/recipients")
def recipients(session: SessionContext = Depends(require_permission("auth.business_otp.read")), db: Session = Depends(get_db_session)):
    if not session.tenant_id or session.tenant_id == "platform_control": raise HTTPException(status_code=409, detail="Select a Business first")
    return {"items": service.list_recipients(db, session.tenant_id)}

@router.put("/recipients")
def save_recipient(payload: RecipientWrite, session: SessionContext = Depends(require_permission("auth.business_otp.manage")), db: Session = Depends(get_db_session)):
    if not session.tenant_id or session.tenant_id == "platform_control" or not session.user_id: raise HTTPException(status_code=409, detail="Select a Business first")
    try: return service.upsert_recipient(db, tenant_id=session.tenant_id, actor_id=session.user_id, recipient_id=payload.id, email=payload.email, label=payload.label, active=payload.active)
    except (ValueError, LookupError) as exc: _error(exc)
