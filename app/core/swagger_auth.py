import secrets
from datetime import datetime, timedelta, UTC
from typing import Annotated
from fastapi import Cookie, Depends, HTTPException, status
from jose import JWTError, jwt
from app.core.config import get_settings, Settings

ALGORITHM = "HS256"


def verify_swagger_session(
    swagger_session: Annotated[str | None, Cookie()] = None,
    settings: Settings = Depends(get_settings),
) -> bool:
  if not settings.swagger_auth_enabled:
    return True
  if not swagger_session:
    return False
  try:
    payload = jwt.decode(
        swagger_session, settings.jwt_secret, algorithms=[ALGORITHM]
    )
    return payload.get("sub") == "swagger"
  except JWTError:
    return False


def swagger_json_auth(
    authenticated: Annotated[bool, Depends(verify_swagger_session)],
) -> None:
  if not authenticated:
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized",
    )


def create_swagger_session_token(settings: Settings) -> str:
  expire_at = datetime.now(tz=UTC) + timedelta(hours=24)
  payload = {
      "sub": "swagger",
      "exp": int(expire_at.timestamp()),
  }
  return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)
