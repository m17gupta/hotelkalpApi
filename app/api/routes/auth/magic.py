from datetime import UTC, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.models import UserModel
from app.db.session import get_db_session
from app.schemas.requests import MagicLoginRequest
from app.schemas.responses import LoginResponse
from app.services.auth import get_user_permissions
from urllib.parse import urlparse

router = APIRouter(tags=["auth - Magic Link"])

def _magic_login_enabled(settings: Settings) -> bool:
    api_host = (urlparse(settings.public_api_url).hostname or "").lower()
    return (
        settings.allow_magic_login
        and settings.env in {"development", "test", "testing"}
        and api_host in {"localhost", "127.0.0.1", "::1"}
    )


@router.get("/magic/options", summary="List available magic-login users")
def get_magic_options(
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    if not _magic_login_enabled(settings):
        return {"users": []}

    users = db.scalars(
        select(UserModel)
        .where(UserModel.role.in_(["platform_owner", "super_admin", "platform_admin", "tenant_admin"]))
        .limit(10)
    ).all()

    from app.api.routes.auth.users import _resolve_tenant_slug

    options = []
    for user in users:
        tenant_slug = _resolve_tenant_slug(db, user.tenant_id) if user.tenant_id else None
        options.append({
            "id": user.id,
            "email": user.email,
            "role": user.role,
            "name": user.name or user.email.split("@")[0].capitalize(),
            "tenant_slug": tenant_slug,
        })

    return {"users": options}


@router.post("/magic/login", response_model=LoginResponse, summary="Magic login as a selected user")
def magic_login(
    payload: MagicLoginRequest,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> LoginResponse:
    if not _magic_login_enabled(settings):
        raise HTTPException(status_code=403, detail="Magic login disabled in this environment")

    from app.api.routes.auth.users import _serialize_user_session

    user = db.get(UserModel, payload.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    permissions = get_user_permissions(db, user.id, user.tenant_id, user.agency_id)
    session_payload = _serialize_user_session(db, user, permissions=permissions)
    expires_at = datetime.now(tz=UTC) + timedelta(hours=8)
    token = create_access_token(
        id=user.id, email=user.email, tenant_id=session_payload.tenant_id,
        agency_id=user.agency_id, role=user.role,
        settings=settings, password_hash=user.hashed_password,
    )

    response.set_cookie(
        key="auth_token", value=token, httponly=True, secure=False,
        samesite="lax", max_age=1440 * 60, path="/",
    )

    return LoginResponse(
        access_token=token,
        expires_at=expires_at.isoformat(),
        session=session_payload,
    )
