from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.modules.ai_dashboard.services.auth_service import get_current_auth_context
from app.modules.ai_dashboard.services.kalpbodh_service import KalpBodhService, get_kalpbodh_service

router = APIRouter(prefix="/api/ai", tags=["AI Terminal"])


class ChatMessageInput(BaseModel):
    role: str = Field(..., min_length=1, max_length=20)
    content: str = Field(..., min_length=1, max_length=8000)


class LegacyHistoryInput(BaseModel):
    role: str = Field(..., min_length=1, max_length=20)
    content: str = Field(..., min_length=1, max_length=8000)


class AiChatRequest(BaseModel):
    messages: list[ChatMessageInput] = Field(default_factory=list)
    message: Optional[str] = Field(default=None, max_length=8000)
    conversationHistory: list[LegacyHistoryInput] = Field(default_factory=list)
    tenant_id: Optional[str] = None
    session_id: Optional[str] = None
    route_context: Optional[str] = Field(default="/terminal", max_length=200)


@router.post("/chat")
async def ai_chat(
    payload: AiChatRequest,
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    service: KalpBodhService = Depends(get_kalpbodh_service),
):
    user_message = ""
    if payload.messages:
        for item in reversed(payload.messages):
            if str(item.role).strip().lower() == "user" and str(item.content).strip():
                user_message = str(item.content).strip()
                break
    if not user_message and payload.message:
        user_message = str(payload.message).strip()

    if not user_message:
        raise HTTPException(status_code=422, detail="Provide either messages[] with a user message or message")

    try:
        result = await service.respond(
            tenant_id=payload.tenant_id,
            session_id=payload.session_id,
            message=user_message,
            route_context=payload.route_context or "/terminal",
            auth_context=auth_context,
            persist=bool(payload.session_id),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"AI terminal failed: {exc}") from exc

    warnings = list(result.get("warnings") or [])
    warning_obj = result.get("warning")
    if warning_obj and isinstance(warning_obj, dict):
        warning_msg = str(warning_obj.get("message") or "").strip()
        if warning_msg:
            warnings.append(warning_msg)

    # Canonical + legacy compatibility keys.
    return {
        "success": True,
        "reply": result.get("answer"),
        "message": result.get("answer"),
        "suggestions": result.get("suggestions", []),
        "action": result.get("action"),
        "provider": result.get("provider"),
        "model": result.get("model"),
        "warnings": warnings,
        "warning": warning_obj,
        "session_id": result.get("session_id"),
    }
