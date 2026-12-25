from datetime import UTC, datetime, timedelta
import hashlib
import base64
import json
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.config import Settings, get_settings
from app.core.security import SessionContext, create_access_token, get_current_session
from app.db.models import UserModel
from app.db.session import get_db_session
from app.schemas.requests import SSOCreateRequest, SSOExchangeRequest
from app.schemas.responses import LoginResponse
from app.services.auth import get_user_permissions

router = APIRouter(tags=["auth - SSO"])

sso_codes: dict[str, dict[str, object]] = {}
exchanged_sso_sessions: dict[str, dict[str, object]] = {}

SSO_CODE_TTL_SECONDS = 300


def generate_challenge(code_verifier: str) -> str:
    sha256 = hashlib.sha256(code_verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(sha256).decode("utf-8").rstrip("=")


def verify_pkce(code_verifier: str, stored_code_challenge: str) -> bool:
    return generate_challenge(code_verifier) == stored_code_challenge


def _store_sso_code(code: str, details: dict[str, object]) -> None:
    sso_codes[code] = details


def _pop_sso_code(code: str) -> dict[str, object] | None:
    return sso_codes.pop(code, None)


@router.post("/sso/create", summary="Create an SSO authorization code")
async def sso_create(
    payload: SSOCreateRequest,
    db: Session = Depends(get_db_session),
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
):
    if not session:
        raise HTTPException(status_code=403, detail="You are not authorized to access this resource.")

    user = db.scalar(select(UserModel).where(UserModel.id == session.user_id))

    from app.api.routes.auth.users import _resolve_tenant_slug
    tenant_slug = _resolve_tenant_slug(db, user.tenant_id) if user else None

    token = create_access_token(
        id=user.id, email=user.email, tenant_id=tenant_slug,
        agency_id=user.agency_id, role=user.role,
        settings=settings, password_hash=user.hashed_password,
    )

    expires_at = datetime.now(tz=UTC) + timedelta(seconds=SSO_CODE_TTL_SECONDS)
    details = {
        "authCode": token,
        "userId": user.id,
        "codeChallenge": payload.codeChallenge,
        "expiresAt": expires_at.isoformat(),
        "codeVerifier": payload.codeVerifier,
    }
    _store_sso_code(token, details)

    return {"success": True, "code": token}


@router.post("/sso/exchange", response_model=LoginResponse, summary="Exchange an SSO code for a session")
async def sso_exchange(
    response: Response,
    code: SSOExchangeRequest,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    if not code.code:
        raise HTTPException(status_code=403, detail="You are not authorized to access this resource.")

    details = _pop_sso_code(code.code)
    is_secure = settings.env not in ("local", "development")
    samesite_flag = "none" if is_secure else "lax"
    if not details:
        cached = exchanged_sso_sessions.get(code.code)
        if cached and cached.get("expires_at_timestamp", 0) > datetime.now(tz=UTC).timestamp():
            token = cached["token"]
            from app.core.security import decode_access_token
            from app.services.account_sessions import assert_credential
            cached_payload = decode_access_token(token, settings)
            cached_user = db.get(UserModel, cached_payload.id)
            if cached_user is None:
                raise HTTPException(401, 'Account no longer available.')
            assert_credential(db, cached_user, cached_payload, settings)
            response.set_cookie(
                key="auth_token", value=token, httponly=False, secure=is_secure,
                samesite=samesite_flag, max_age=1440 * 60, path="/",
            )
            return cached["response"]
        raise HTTPException(status_code=403, detail="Invalid or expired SSO code.")

    expires_at_str = details.get("expiresAt")
    if not expires_at_str or isinstance(expires_at_str, str) and datetime.fromisoformat(expires_at_str) < datetime.now(tz=UTC):
        raise HTTPException(status_code=403, detail="SSO code expired.")

    code_verifier = details.get("codeVerifier")
    code_challenge = details.get("codeChallenge")
    user_id = details.get("userId")

    if not verify_pkce(str(code_verifier), str(code_challenge)):
        raise HTTPException(status_code=403, detail="PKCE verification failed.")

    user = db.scalar(select(UserModel).where(UserModel.id == str(user_id)))
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    from app.core.security import decode_access_token
    from app.services.account_sessions import assert_credential
    assert_credential(db, user, decode_access_token(code.code, settings), settings)

    from app.api.routes.auth.users import _serialize_user_session, _resolve_tenant_slug

    permissions = get_user_permissions(db, user.id, user.tenant_id, user.agency_id)
    expires_at = datetime.now(tz=UTC) + timedelta(hours=8)
    tenant_slug = _resolve_tenant_slug(db, user.tenant_id)

    token = create_access_token(
        id=user.id, email=user.email, tenant_id=tenant_slug,
        agency_id=user.agency_id, role=user.role,
        settings=settings, password_hash=user.hashed_password,
    )

    response.set_cookie(
        key="auth_token", value=token, httponly=False, secure=is_secure,
        samesite=samesite_flag, max_age=1440 * 60, path="/",
    )

    login_resp = LoginResponse(
        access_token=token,
        expires_at=expires_at.isoformat(),
        session=_serialize_user_session(db, user, permissions=permissions),
    )

    exchanged_sso_sessions[code.code] = {
        "response": login_resp,
        "token": token,
        "expires_at_timestamp": (datetime.now(tz=UTC) + timedelta(seconds=60)).timestamp(),
    }

    return login_resp
