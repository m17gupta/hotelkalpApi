"""
Kalpa AI Agent - JWT Authentication Service
Shared token verification for knowledge/learning/sentinel routes.
"""
import datetime
import os
from typing import Any, Dict

import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.role_contract import normalize_app_role, normalize_role_profile
from app.modules.ai_dashboard.core.security import decode_access_token

# ── Config ──
# Reuses the same JWT_SECRET_KEY as the main KalpTree auth system.
JWT_SECRET = settings.JWT_SECRET_KEY
JWT_ALGORITHM = "HS256"
JWT_EXPIRY_HOURS = 24

# Kalpa AI admin credentials — separate from the KalpTree DB admin
KALPA_ADMIN_USERNAME = os.getenv("KALPTREE_ADMIN_USERNAME", os.getenv("ADMIN_USERNAME", "kalptree_admin"))
KALPA_ADMIN_PASSWORD_HASH = os.getenv("ADMIN_PASSWORD_HASH", "")

security = HTTPBearer()

router = APIRouter(prefix="/v1/kalpa-auth", tags=["Kalpa Auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    username: str


def create_token(username: str) -> str:
    payload = {
        "sub": username,
        "iat": datetime.datetime.utcnow(),
        "exp": datetime.datetime.utcnow() + datetime.timedelta(hours=JWT_EXPIRY_HOURS),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def verify_token_claims(credentials: HTTPAuthorizationCredentials = Depends(security)) -> Dict[str, Any]:
    """Dependency to verify JWT and return normalized token claims."""
    try:
        payload = decode_access_token(credentials.credentials)
        username = str(payload.get("sub") or payload.get("username") or "").strip()
        if not username:
            raise HTTPException(status_code=401, detail="Token payload missing username")

        tenant_id = str(payload.get("tenant_id") or "").strip() or None
        role = normalize_app_role(payload.get("role"), tenant_id)
        role_profile = normalize_role_profile(payload.get("role_profile") or payload.get("role"), tenant_id)
        company_name = str(payload.get("company_name") or "").strip() or None

        if role == "business_admin" and not tenant_id:
            raise HTTPException(status_code=401, detail="Token payload missing tenant_id")

        return {
            "username": username,
            "role": role,
            "role_profile": role_profile,
            "tenant_id": tenant_id,
            "company_name": company_name,
        }
    except jwt.ExpiredSignatureError as e:
        raise HTTPException(status_code=401, detail=f"Token expired: {e}")
    except jwt.InvalidTokenError as e:
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=401, detail=str(e))


def verify_token(credentials: HTTPAuthorizationCredentials = Depends(security)) -> str:
    """Backward-compatible dependency that returns only username."""
    claims = verify_token_claims(credentials)
    return str(claims.get("username"))


@router.post("/login", response_model=TokenResponse)
async def login(request: LoginRequest):
    """Authenticate and receive a JWT token for the AI Training Center."""
    from passlib.context import CryptContext
    pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

    username_ok = request.username == KALPA_ADMIN_USERNAME
    # Support both hashed password (production) and plain fallback (dev)
    if KALPA_ADMIN_PASSWORD_HASH:
        password_ok = pwd_context.verify(request.password, KALPA_ADMIN_PASSWORD_HASH)
    else:
        password_ok = False  # No hash configured

    if not username_ok or not password_ok:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token = create_token(request.username)
    return TokenResponse(
        access_token=token,
        expires_in=JWT_EXPIRY_HOURS * 3600,
        username=request.username,
    )


@router.get("/me")
async def get_me(username: str = Depends(verify_token)):
    """Check if the current Kalpa AI token is valid."""
    return {"username": username, "authenticated": True}
