from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.modules.ai_dashboard.core.role_contract import build_role_contract_snapshot
from app.modules.ai_dashboard.services.auth_service import AuthService, get_current_auth_context
from app.modules.ai_dashboard.services.session_service import SessionService, get_session_service

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


class ConnectPayload(BaseModel):
    username: str
    password: str


class RefreshPayload(BaseModel):
    session_id: str = Field(..., min_length=8)
    refresh_token: str = Field(..., min_length=24)


class LogoutPayload(BaseModel):
    session_id: str | None = None


def _session_scope_tenant(auth_context: dict) -> str | None:
    session_role = str(auth_context.get("session_role") or auth_context.get("role") or "").strip().lower()
    if session_role == "super_admin":
        return None
    return str(auth_context.get("session_tenant_id") or auth_context.get("tenant_id") or "").strip() or None


@router.post("/connect")
async def connect_to_db(
    payload: ConnectPayload,
    request: Request,
    auth_service: AuthService = Depends()
):
    """
    Dynamically authenticates with passing credentials, using the environment MONGODB_URI
    """
    token = await auth_service.authenticate_and_connect(
        payload,
        user_agent=request.headers.get("user-agent"),
        ip_address=(request.client.host if request.client else None),
    )
    return token


@router.post("/refresh")
async def refresh_auth_token(
    payload: RefreshPayload,
    request: Request,
    session_service: SessionService = Depends(get_session_service),
):
    return await session_service.refresh_tokens(
        session_id=payload.session_id,
        refresh_token=payload.refresh_token,
        user_agent=request.headers.get("user-agent"),
        ip_address=(request.client.host if request.client else None),
    )


@router.get("/sessions")
async def list_my_sessions(
    auth_context: dict = Depends(get_current_auth_context),
    session_service: SessionService = Depends(get_session_service),
):
    return {
        "sessions": await session_service.list_sessions(
            username=str(auth_context.get("username") or ""),
            tenant_id=_session_scope_tenant(auth_context),
            include_revoked=False,
            limit=100,
        )
    }


@router.post("/logout")
async def logout(
    payload: LogoutPayload,
    auth_context: dict = Depends(get_current_auth_context),
    session_service: SessionService = Depends(get_session_service),
):
    session_id = payload.session_id or str(auth_context.get("session_id") or "")
    revoked = await session_service.revoke_session(
        session_id=session_id,
        username=str(auth_context.get("username") or ""),
    )
    return {"ok": revoked, "session_id": session_id}


@router.post("/logout-all")
async def logout_all(
    auth_context: dict = Depends(get_current_auth_context),
    session_service: SessionService = Depends(get_session_service),
):
    revoked_count = await session_service.revoke_all_sessions(
        username=str(auth_context.get("username") or ""),
        tenant_id=_session_scope_tenant(auth_context),
        exclude_session_id=str(auth_context.get("session_id") or "") or None,
    )
    return {"ok": True, "revoked_sessions": revoked_count}


@router.get("/role-contract")
async def role_contract():
    """
    Exposes the inherited Kalpzero role/scope contract and Kalptree runtime mapping.
    Frontend can consume this to build deterministic role-aware navigation.
    """
    return build_role_contract_snapshot()
