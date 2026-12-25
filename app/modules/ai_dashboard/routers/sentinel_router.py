from __future__ import annotations

import base64
import asyncio
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel
from pymongo.errors import PyMongoError, ServerSelectionTimeoutError
import warnings

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.database import get_motor_client
from app.modules.ai_dashboard.services.kalpa_auth import verify_token, verify_token_claims
from app.modules.ai_dashboard.services.sentinel.business_context import (
    build_business_snapshot,
    build_next_actions,
    resolve_generation_prompt,
)

# Ignore Pydantic V1 deprecation warnings from LangChain
warnings.filterwarnings("ignore", category=UserWarning, module="langchain_core")
warnings.filterwarnings("ignore", category=UserWarning, module="pydantic")

from app.modules.ai_dashboard.services.sentinel.core.langchain_orchestrator import LangChainSentinelOrchestrator as SentinelOrchestrator
from app.modules.ai_dashboard.services.sentinel.core.vision_helpers import detect_all_items

try:
    from openai import OpenAI
except Exception:  # pragma: no cover - runtime dependency handling
    OpenAI = None  # type: ignore[assignment]

router = APIRouter()

# Initialize orchestrator lazily or globally
_sentinel = None

def get_sentinel():
    global _sentinel
    if _sentinel is None:
        _sentinel = SentinelOrchestrator()
    return _sentinel


_openai_client: OpenAI | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_openai_client() -> OpenAI:
    global _openai_client
    if OpenAI is None:
        raise HTTPException(status_code=503, detail="OpenAI SDK is not available in backend runtime.")
    api_key = str(settings.OPENAI_API_KEY or "").strip()
    if not api_key:
        raise HTTPException(status_code=503, detail="OPENAI_API_KEY is not configured on backend.")
    if _openai_client is None:
        _openai_client = OpenAI(api_key=api_key)
    return _openai_client


def _strip_code_fences(content: str) -> str:
    text = str(content or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines:
            lines = lines[1:]
        while lines and lines[-1].strip() == "```":
            lines.pop()
        text = "\n".join(lines).strip()
    return text


def _looks_like_prompt_payload(content: str) -> bool:
    text = str(content or "").lower()
    return any(
        token in text
        for token in (
            "final_website_generation_prompt",
            "media_lab_prompts",
            "non-negotiable build rules",
            "you are a principal web product engineer",
        )
    )


def _to_preview_html(raw_code: str) -> str:
    code = _strip_code_fences(raw_code)
    if "<html" in code.lower():
        return code
    if _looks_like_prompt_payload(code):
        return (
            "<!DOCTYPE html>\n"
            "<html>\n"
            "<head>\n"
            '  <meta charset="UTF-8" />\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
            "  <style>\n"
            "    body { margin: 0; font-family: Inter, Arial, sans-serif; background: #090f1d; color: #e6edf7; padding: 20px; }\n"
            "    .card { border: 1px solid rgba(255,255,255,0.12); border-radius: 12px; padding: 16px; background: rgba(255,255,255,0.03); }\n"
            "    code { color: #8be9fd; }\n"
            "  </style>\n"
            "</head>\n"
            "<body>\n"
            "  <div class='card'>\n"
            "    <h3>Preview not ready</h3>\n"
            "    <p>Model returned prompt text instead of HTML code.</p>\n"
            "    <p>Run generation again after reviewing runtime logs.</p>\n"
            "  </div>\n"
            "</body>\n"
            "</html>"
        )
    return (
        "<!DOCTYPE html>\n"
        "<html>\n"
        "<head>\n"
        '  <meta charset="UTF-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        "  <style>\n"
        "    body { margin: 0; font-family: Inter, Arial, sans-serif; background: #090f1d; color: #e6edf7; }\n"
        "    pre { white-space: pre-wrap; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; padding: 20px; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        f"<pre>{code}</pre>\n"
        "</body>\n"
        "</html>"
    )


def _get_sentinel_asset_dir() -> Path:
    base = Path(str(settings.AI_TRAINING_UPLOAD_DIR or "data/ai_training_uploads")).resolve()
    target = base.parent / "sentinel_assets"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _parse_public_key_bindings() -> dict[str, str | None]:
    raw = str(settings.SENTINEL_PUBLIC_API_KEYS or "").strip()
    if not raw:
        return {}
    bindings: dict[str, str | None] = {}
    for chunk in raw.split(","):
        token = str(chunk or "").strip()
        if not token:
            continue
        if ":" in token:
            key, tenant = token.split(":", 1)
            clean_key = str(key or "").strip()
            clean_tenant = str(tenant or "").strip() or None
        else:
            clean_key = token
            clean_tenant = None
        if clean_key:
            bindings[clean_key] = clean_tenant
    return bindings


def _verify_public_api_key(x_api_key: str | None) -> dict[str, Any]:
    bindings = _parse_public_key_bindings()
    if not bindings:
        raise HTTPException(status_code=503, detail="Sentinel public API keys are not configured.")
    key = str(x_api_key or "").strip()
    if not key or key not in bindings:
        raise HTTPException(status_code=401, detail="Invalid x-api-key.")
    return {"api_key": key, "tenant_id": bindings.get(key)}


def _resolve_tenant_for_public_key(
    *,
    bound_tenant: str | None,
    requested_tenant: str | None,
) -> str | None:
    requested = str(requested_tenant or "").strip() or None
    if bound_tenant and requested and bound_tenant != requested:
        raise HTTPException(status_code=403, detail="This API key is restricted to a different tenant.")
    return bound_tenant or requested


def _resolve_tenant_from_claims(claims: dict[str, Any], requested_tenant: str | None) -> str | None:
    requested = str(requested_tenant or "").strip() or None
    role = str(claims.get("role") or "").strip().lower()
    token_tenant = str(claims.get("tenant_id") or "").strip() or None

    if role == "super_admin":
        return requested or token_tenant

    if not token_tenant:
        raise HTTPException(status_code=403, detail="Tenant context missing for this account")
    if requested and requested != token_tenant:
        raise HTTPException(status_code=403, detail="Cannot access another tenant context")
    return token_tenant


async def _load_dynamic_context(
    *,
    client: AsyncIOMotorClient,
    tenant_id: str | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None]:
    if not tenant_id:
        return None, [], None
    try:
        snapshot = await build_business_snapshot(client=client, tenant_id=tenant_id)
        actions = build_next_actions(snapshot)
        return snapshot, actions, None
    except ServerSelectionTimeoutError:
        return None, [], "Tenant database is unreachable right now. Dynamic suggestions are temporarily disabled."
    except PyMongoError:
        return None, [], "Database query failed while generating dynamic business recommendations."
    except Exception:
        return None, [], "Could not compute business-aware recommendations right now."


async def _load_dynamic_context_capped(
    *,
    client: AsyncIOMotorClient,
    tenant_id: str | None,
    timeout_seconds: float,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None]:
    try:
        return await asyncio.wait_for(
            _load_dynamic_context(client=client, tenant_id=tenant_id),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError:
        return (
            None,
            [],
            f"Business context timed out after {int(timeout_seconds)}s. Using quick intake mode.",
        )


# --- 1. GET OPTIONS ---
@router.post("/scan-options")
async def scan_options(
    user_text: str = Form(...),
    tenant_id: str | None = Form(None),
    reference_image: UploadFile = File(None),
    claims: dict[str, Any] = Depends(verify_token_claims),
    client: AsyncIOMotorClient = Depends(get_motor_client),
):
    try:
        ref_buffer = None
        if reference_image:
            content = await reference_image.read()
            ref_buffer = BytesIO(content)

        resolved_tenant = _resolve_tenant_from_claims(claims, tenant_id)
        result = get_sentinel().scan_website_options(user_text, ref_buffer)

        snapshot, actions, context_error = await _load_dynamic_context(
            client=client,
            tenant_id=resolved_tenant,
        )
        if resolved_tenant:
            result["tenant_id"] = resolved_tenant
        if snapshot:
            result["business_context"] = snapshot
        if actions:
            result["dynamic_recommendations"] = actions
            result["recommended_prompt"] = str(actions[0].get("prompt") or "").strip()
        if context_error:
            result["context_warning"] = context_error

        return {"status": "success", "data": result}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in scan_options: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# --- 2. GENERATE SELECTED ---
class SelectionRequest(BaseModel):
    user_text: str
    style_id: str
    tenant_id: Optional[str] = None
    colors: Optional[str] = "Auto-Detect"
    mode: str = "prompt" 
    pages: Optional[List[str]] = []
    clarifications: Optional[dict[str, str]] = {}


class PublicGenerateRequest(BaseModel):
    user_text: str
    style_id: Optional[str] = "auto"
    tenant_id: Optional[str] = None
    colors: Optional[str] = "Auto-Detect"
    mode: str = "prompt"
    pages: Optional[List[str]] = []
    clarifications: Optional[dict[str, str]] = {}


class PublicScanRequest(BaseModel):
    user_text: str
    tenant_id: Optional[str] = None


class IntakeAnalyzeRequest(BaseModel):
    user_text: str
    tenant_id: Optional[str] = None
    style_id: Optional[str] = "auto"
    pages: Optional[List[str]] = []
    clarifications: Optional[dict[str, str]] = {}


class BuildWebsiteRequest(BaseModel):
    user_text: str
    tenant_id: Optional[str] = None
    style_id: Optional[str] = "auto"
    colors: Optional[str] = "Auto-Detect"
    pages: Optional[List[str]] = []
    clarifications: Optional[dict[str, str]] = {}


class MediaImageRequest(BaseModel):
    prompt: str
    tenant_id: Optional[str] = None
    size: Optional[str] = "1024x1024"
    quality: Optional[str] = "high"


class MediaVideoRequest(BaseModel):
    prompt: str
    tenant_id: Optional[str] = None
    model: Optional[str] = None
    seconds: Optional[int] = 8
    size: Optional[str] = "1280x720"


async def _generate_with_context(
    *,
    user_text: str,
    style_id: str,
    mode: str,
    pages: List[str] | None,
    colors: str | None,
    clarifications: dict[str, str] | None,
    resolved_tenant: str | None,
    client: AsyncIOMotorClient,
) -> dict[str, Any]:
    sentinel = get_sentinel()
    snapshot, actions, context_error = await _load_dynamic_context_capped(
        client=client,
        tenant_id=resolved_tenant,
        timeout_seconds=8.0,
    )
    final_user_text, context_meta = resolve_generation_prompt(
        user_text=user_text,
        snapshot=snapshot,
        actions=actions,
    )
    final_user_text = sentinel.merge_clarifications(final_user_text, clarifications)

    if mode == "code":
        result = sentinel.render_code(
            user_text=final_user_text,
            style_id=style_id,
            pages=pages,
            colors=colors,
        )
    else:
        result = sentinel.render_final_prompt(
            user_text=final_user_text,
            style_id=style_id,
            pages=pages,
            colors=colors,
            fast=True,
        )

    return {
        "status": "success",
        "engineered_prompt": result,
        "meta": {
            "tenant_id": resolved_tenant,
            "context_warning": context_error,
            "dynamic_recommendations": actions,
            "enriched_user_text": final_user_text,
            **context_meta,
        },
    }


async def _build_website_with_context(
    *,
    user_text: str,
    style_id: str,
    pages: List[str] | None,
    colors: str | None,
    clarifications: dict[str, str] | None,
    resolved_tenant: str | None,
    client: AsyncIOMotorClient,
) -> dict[str, Any]:
    sentinel = get_sentinel()
    snapshot, actions, context_error = await _load_dynamic_context_capped(
        client=client,
        tenant_id=resolved_tenant,
        timeout_seconds=8.0,
    )

    base_user_text, context_meta = resolve_generation_prompt(
        user_text=user_text,
        snapshot=snapshot,
        actions=actions,
    )

    intake = sentinel.analyze_intake(
        user_text=base_user_text,
        pages=pages,
        clarifications=clarifications,
    )
    enriched_user_text = str(intake.get("enriched_user_text") or base_user_text).strip() or base_user_text

    runtime = [
        {
            "ts": _now_iso(),
            "stage": "intake",
            "message": "Resolved user intent and requirement structure.",
        },
        {
            "ts": _now_iso(),
            "stage": "planning",
            "message": "Built dynamic page plan and feature decisions.",
        },
    ]

    final_prompt = sentinel.render_final_prompt(
        user_text=enriched_user_text,
        style_id=style_id,
        pages=pages,
        colors=colors,
        fast=True,
    )
    runtime.append(
        {
            "ts": _now_iso(),
            "stage": "prompt",
            "message": "Generated execution-ready website prompt.",
        }
    )

    generated_code = sentinel.render_code(
        user_text=enriched_user_text,
        style_id=style_id,
        pages=pages,
        colors=colors,
        prebuilt_prompt=final_prompt,
    )
    runtime.append(
        {
            "ts": _now_iso(),
            "stage": "code",
            "message": "Generated website code artifact.",
        }
    )
    runtime.append(
        {
            "ts": _now_iso(),
            "stage": "preview",
            "message": "Prepared preview document for live rendering.",
        }
    )

    return {
        "status": "success",
        "analysis": intake,
        "artifact": {
            "prompt": final_prompt,
            "execution_prompt": enriched_user_text,
            "code": generated_code,
            "preview_html": _to_preview_html(generated_code),
        },
        "runtime": runtime,
        "meta": {
            "tenant_id": resolved_tenant,
            "context_warning": context_error,
            "dynamic_recommendations": actions,
            "enriched_user_text": enriched_user_text,
            **context_meta,
        },
    }

@router.post("/generate-selected")
async def generate_selected(
    req: SelectionRequest,
    claims: dict[str, Any] = Depends(verify_token_claims),
    client: AsyncIOMotorClient = Depends(get_motor_client),
):
    try:
        resolved_tenant = _resolve_tenant_from_claims(claims, req.tenant_id)
        return await _generate_with_context(
            user_text=req.user_text,
            style_id=req.style_id,
            mode=req.mode,
            pages=req.pages,
            colors=req.colors,
            clarifications=req.clarifications,
            resolved_tenant=resolved_tenant,
            client=client,
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"Backend Error in generate_selected: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))


# --- 3. INVENTORY TOOL ---
@router.post("/detect-inventory")
async def detect_inventory(
    reference_image: UploadFile = File(...),
    username: str = Depends(verify_token)
):
    try:
        content = await reference_image.read()
        ref_buffer = BytesIO(content)
        inventory = detect_all_items(ref_buffer)
        return {"status": "success", "inventory": inventory}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in detect_inventory: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/assets/upload")
async def upload_asset(
    asset: UploadFile = File(...),
    asset_type: str = Form("logo"),
    tenant_id: str | None = Form(None),
    claims: dict[str, Any] = Depends(verify_token_claims),
):
    try:
        resolved_tenant = _resolve_tenant_from_claims(claims, tenant_id)
        asset_kind = str(asset_type or "logo").strip().lower() or "logo"
        filename = str(asset.filename or "asset.bin").strip() or "asset.bin"
        suffix = Path(filename).suffix.lower()

        allowed = {".png", ".jpg", ".jpeg", ".webp", ".svg"}
        if suffix and suffix not in allowed:
            raise HTTPException(status_code=400, detail="Unsupported file type. Upload png/jpg/webp/svg.")

        content = await asset.read()
        if not content:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(content) > 8 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="File is too large. Max allowed is 8MB.")

        safe_tenant = str(resolved_tenant or "shared").strip().replace("/", "_")
        tenant_dir = _get_sentinel_asset_dir() / safe_tenant
        tenant_dir.mkdir(parents=True, exist_ok=True)

        stored_name = f"{asset_kind}_{uuid4().hex}{suffix or '.bin'}"
        stored_path = tenant_dir / stored_name
        stored_path.write_bytes(content)

        mime = str(asset.content_type or "application/octet-stream")
        data_url = ""
        if mime.startswith("image/"):
            encoded = base64.b64encode(content).decode("utf-8")
            data_url = f"data:{mime};base64,{encoded}"

        return {
            "status": "success",
            "asset": {
                "asset_type": asset_kind,
                "tenant_id": resolved_tenant,
                "original_filename": filename,
                "stored_filename": stored_name,
                "stored_path": str(stored_path),
                "mime_type": mime,
                "size_bytes": len(content),
                "data_url": data_url,
                "asset_ref": f"sentinel_asset://{safe_tenant}/{stored_name}",
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in upload_asset: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/intake/analyze")
async def analyze_intake(
    req: IntakeAnalyzeRequest,
    claims: dict[str, Any] = Depends(verify_token_claims),
    client: AsyncIOMotorClient = Depends(get_motor_client),
):
    try:
        resolved_tenant = _resolve_tenant_from_claims(claims, req.tenant_id)
        snapshot, actions, context_error = await _load_dynamic_context_capped(
            client=client,
            tenant_id=resolved_tenant,
            timeout_seconds=8.0,
        )
        base_user_text, context_meta = resolve_generation_prompt(
            user_text=req.user_text,
            snapshot=snapshot,
            actions=actions,
        )
        analysis = get_sentinel().analyze_intake(
            user_text=base_user_text,
            pages=req.pages,
            clarifications=req.clarifications,
            fast=True,
        )
        return {
            "status": "success",
            "analysis": analysis,
            "meta": {
                "tenant_id": resolved_tenant,
                "context_warning": context_error,
                "dynamic_recommendations": actions,
                **context_meta,
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in analyze_intake: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/build-website")
async def build_website(
    req: BuildWebsiteRequest,
    claims: dict[str, Any] = Depends(verify_token_claims),
    client: AsyncIOMotorClient = Depends(get_motor_client),
):
    try:
        resolved_tenant = _resolve_tenant_from_claims(claims, req.tenant_id)
        return await _build_website_with_context(
            user_text=req.user_text,
            style_id=str(req.style_id or "auto").strip() or "auto",
            pages=req.pages,
            colors=req.colors,
            clarifications=req.clarifications,
            resolved_tenant=resolved_tenant,
            client=client,
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in build_website: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/capabilities")
async def sentinel_capabilities(claims: dict[str, Any] = Depends(verify_token_claims)):
    _ = claims
    sentinel = get_sentinel()
    active_prompt_model = str(getattr(sentinel, "prompt_model_name", "") or settings.SENTINEL_MODEL or "gpt-4o")
    active_code_model = str(
        getattr(sentinel, "code_model_name", "")
        or settings.SENTINEL_CODE_MODEL
        or settings.SENTINEL_MODEL
        or "gpt-4o"
    )
    return {
        "status": "success",
        "capabilities": {
            "prompt_generation": True,
            "website_generation": True,
            "image_generation": bool(str(settings.OPENAI_API_KEY or "").strip()),
            "video_generation": bool(str(settings.OPENAI_API_KEY or "").strip()),
            "models": {
                "prompt_model": active_prompt_model,
                "code_model": active_code_model,
                "image_model": str(settings.SENTINEL_IMAGE_MODEL or "gpt-image-1"),
                "video_model": str(settings.SENTINEL_VIDEO_MODEL or "sora-2"),
            },
        },
    }


@router.post("/media/image")
async def generate_image(
    req: MediaImageRequest,
    claims: dict[str, Any] = Depends(verify_token_claims),
):
    _ = _resolve_tenant_from_claims(claims, req.tenant_id)
    try:
        prompt = str(req.prompt or "").strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="Prompt is required for image generation.")
        client = _get_openai_client()
        model = str(settings.SENTINEL_IMAGE_MODEL or "gpt-image-1").strip() or "gpt-image-1"
        desired_size = str(req.size or "1024x1024").strip() or "1024x1024"
        desired_quality = str(req.quality or "high").strip() or "high"

        response = None
        provider_errors: list[str] = []
        for attempt in (
            {"model": model, "prompt": prompt, "size": desired_size, "quality": desired_quality},
            {"model": model, "prompt": prompt, "size": desired_size},
            {"model": model, "prompt": prompt},
        ):
            try:
                response = client.images.generate(**attempt)
                break
            except Exception as err:
                provider_errors.append(str(err))

        if response is None:
            last_error = provider_errors[-1] if provider_errors else "image generation failed"
            raise HTTPException(status_code=502, detail=f"Image provider rejected request: {last_error}")

        image = (response.data or [None])[0]
        if not image:
            raise HTTPException(status_code=502, detail="Image provider returned empty result.")
        image_b64 = str(getattr(image, "b64_json", "") or "")
        image_url = str(getattr(image, "url", "") or "")
        data_url = f"data:image/png;base64,{image_b64}" if image_b64 else ""
        return {
            "status": "success",
            "model": model,
            "size": desired_size,
            "created_at": _now_iso(),
            "image_base64": image_b64,
            "image_data_url": data_url,
            "image_url": image_url,
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in generate_image: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/media/video")
async def generate_video(
    req: MediaVideoRequest,
    claims: dict[str, Any] = Depends(verify_token_claims),
):
    _ = _resolve_tenant_from_claims(claims, req.tenant_id)
    try:
        prompt = str(req.prompt or "").strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="Prompt is required for video generation.")
        client = _get_openai_client()
        model = str(req.model or settings.SENTINEL_VIDEO_MODEL or "sora-2").strip() or "sora-2"
        requested_seconds = int(req.seconds or 8)
        if requested_seconds <= 4:
            seconds = "4"
        elif requested_seconds <= 8:
            seconds = "8"
        else:
            seconds = "12"
        size = str(req.size or "1280x720").strip() or "1280x720"
        video = None
        provider_errors: list[str] = []
        for attempt in (
            {"model": model, "prompt": prompt, "seconds": seconds, "size": size},
            {"model": model, "prompt": prompt, "seconds": seconds},
            {"model": model, "prompt": prompt, "seconds": "8"},
        ):
            try:
                video = client.videos.create(**attempt)
                break
            except Exception as err:
                provider_errors.append(str(err))

        if video is None:
            last_error = provider_errors[-1] if provider_errors else "video generation failed"
            raise HTTPException(status_code=502, detail=f"Video provider rejected request: {last_error}")

        payload = video.model_dump() if hasattr(video, "model_dump") else {}
        video_id = str(payload.get("id") or "").strip()
        return {
            "status": "accepted",
            "model": model,
            "seconds": seconds,
            "created_at": _now_iso(),
            "video": payload,
            "video_id": video_id,
            "poll_endpoint": f"/v1/sentinel/media/video/{video_id}" if video_id else None,
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in generate_video: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/media/video/{video_id}")
async def get_video_status(
    video_id: str,
    claims: dict[str, Any] = Depends(verify_token_claims),
):
    _ = claims
    try:
        client = _get_openai_client()
        video = client.videos.retrieve(video_id)
        payload = video.model_dump() if hasattr(video, "model_dump") else {}
        return {
            "status": "success",
            "video_id": video_id,
            "video": payload,
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in get_video_status: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/public/scan-options")
async def public_scan_options(
    req: PublicScanRequest,
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
    client: AsyncIOMotorClient = Depends(get_motor_client),
):
    try:
        key_context = _verify_public_api_key(x_api_key)
        resolved_tenant = _resolve_tenant_for_public_key(
            bound_tenant=key_context.get("tenant_id"),
            requested_tenant=req.tenant_id,
        )

        result = get_sentinel().scan_website_options(req.user_text, None)
        snapshot, actions, context_error = await _load_dynamic_context(
            client=client,
            tenant_id=resolved_tenant,
        )
        if resolved_tenant:
            result["tenant_id"] = resolved_tenant
        if snapshot:
            result["business_context"] = snapshot
        if actions:
            result["dynamic_recommendations"] = actions
            result["recommended_prompt"] = str(actions[0].get("prompt") or "").strip()
        if context_error:
            result["context_warning"] = context_error

        return {"status": "success", "data": result}
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in public_scan_options: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/public/intake/analyze")
async def public_analyze_intake(
    req: IntakeAnalyzeRequest,
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
    client: AsyncIOMotorClient = Depends(get_motor_client),
):
    try:
        key_context = _verify_public_api_key(x_api_key)
        resolved_tenant = _resolve_tenant_for_public_key(
            bound_tenant=key_context.get("tenant_id"),
            requested_tenant=req.tenant_id,
        )
        snapshot, actions, context_error = await _load_dynamic_context_capped(
            client=client,
            tenant_id=resolved_tenant,
            timeout_seconds=8.0,
        )
        base_user_text, context_meta = resolve_generation_prompt(
            user_text=req.user_text,
            snapshot=snapshot,
            actions=actions,
        )
        analysis = get_sentinel().analyze_intake(
            user_text=base_user_text,
            pages=req.pages,
            clarifications=req.clarifications,
            fast=True,
        )
        return {
            "status": "success",
            "analysis": analysis,
            "meta": {
                "tenant_id": resolved_tenant,
                "context_warning": context_error,
                "dynamic_recommendations": actions,
                **context_meta,
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in public_analyze_intake: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/public/build-website")
async def public_build_website(
    req: BuildWebsiteRequest,
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
    client: AsyncIOMotorClient = Depends(get_motor_client),
):
    try:
        key_context = _verify_public_api_key(x_api_key)
        resolved_tenant = _resolve_tenant_for_public_key(
            bound_tenant=key_context.get("tenant_id"),
            requested_tenant=req.tenant_id,
        )
        return await _build_website_with_context(
            user_text=req.user_text,
            style_id=str(req.style_id or "auto").strip() or "auto",
            pages=req.pages,
            colors=req.colors,
            clarifications=req.clarifications,
            resolved_tenant=resolved_tenant,
            client=client,
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in public_build_website: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/public/generate")
async def public_generate(
    req: PublicGenerateRequest,
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
    client: AsyncIOMotorClient = Depends(get_motor_client),
):
    try:
        key_context = _verify_public_api_key(x_api_key)
        resolved_tenant = _resolve_tenant_for_public_key(
            bound_tenant=key_context.get("tenant_id"),
            requested_tenant=req.tenant_id,
        )
        return await _generate_with_context(
            user_text=req.user_text,
            style_id=str(req.style_id or "auto").strip() or "auto",
            mode=req.mode,
            pages=req.pages,
            colors=req.colors,
            clarifications=req.clarifications,
            resolved_tenant=resolved_tenant,
            client=client,
        )
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in public_generate: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/public/health")
async def public_health(x_api_key: str | None = Header(default=None, alias="x-api-key")):
    key_context = _verify_public_api_key(x_api_key)
    return {
        "status": "ok",
        "public_api": True,
        "tenant_scope": key_context.get("tenant_id"),
        "engine": "langchain_sentinel",
    }


@router.get("/public/capabilities")
async def public_capabilities(x_api_key: str | None = Header(default=None, alias="x-api-key")):
    key_context = _verify_public_api_key(x_api_key)
    sentinel = get_sentinel()
    active_prompt_model = str(getattr(sentinel, "prompt_model_name", "") or settings.SENTINEL_MODEL or "gpt-4o")
    active_code_model = str(
        getattr(sentinel, "code_model_name", "")
        or settings.SENTINEL_CODE_MODEL
        or settings.SENTINEL_MODEL
        or "gpt-4o"
    )
    return {
        "status": "success",
        "tenant_scope": key_context.get("tenant_id"),
        "capabilities": {
            "prompt_generation": True,
            "website_generation": True,
            "image_generation": bool(str(settings.OPENAI_API_KEY or "").strip()),
            "video_generation": bool(str(settings.OPENAI_API_KEY or "").strip()),
            "models": {
                "prompt_model": active_prompt_model,
                "code_model": active_code_model,
                "image_model": str(settings.SENTINEL_IMAGE_MODEL or "gpt-image-1"),
                "video_model": str(settings.SENTINEL_VIDEO_MODEL or "sora-2"),
            },
        },
    }
