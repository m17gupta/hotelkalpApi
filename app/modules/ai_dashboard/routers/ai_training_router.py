from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.services.ai_training_service import AITrainingService, get_ai_training_service
from app.modules.ai_dashboard.services.auth_service import (
    get_current_auth_context,
    get_current_auth_context_optional,
    require_write_access,
)
from app.modules.ai_dashboard.services.tenant_settings_service import TenantSettingsService, get_tenant_settings_service

router = APIRouter(prefix="/api/ai-training", tags=["AI Training V2"])

_ALLOWED_SOURCE_TYPES = {"github", "url", "document", "text", "supabase", "sql_file", "mongodb", "s3"}
_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,63}$")
_RUN_STATES = {"queued", "running", "completed", "failed", "cancelled"}
_SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_S3_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_UI_SURFACE_HEADER = "x-kalptree-ui-surface"


class SourceCreateRequest(BaseModel):
    tenant_id: Optional[str] = None
    source_id: Optional[str] = None
    name: str
    source_type: Literal["github", "url", "document", "text", "supabase", "sql_file", "mongodb", "s3"] = "github"
    source_url: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    agent_names: list[str] = Field(default_factory=list)


class SourceUpdateRequest(BaseModel):
    tenant_id: Optional[str] = None
    name: Optional[str] = None
    source_type: Optional[Literal["github", "url", "document", "text", "supabase", "sql_file", "mongodb", "s3"]] = None
    source_url: Optional[str] = None
    config: Optional[dict[str, Any]] = None
    agent_names: Optional[list[str]] = None


class SourceSyncRequest(BaseModel):
    tenant_id: Optional[str] = None
    agent_names: list[str] = Field(default_factory=list)
    mode: Literal["sync", "reindex"] = "sync"


class MongoDiscoverRequest(BaseModel):
    tenant_id: Optional[str] = None
    mongodb_uri: str
    include_system: bool = False


class SourceTestGenerateRequest(BaseModel):
    tenant_id: Optional[str] = None
    agent_name: str
    max_cases: int = Field(default=24, ge=4, le=120)
    include_boundary: bool = True
    replace_existing: bool = True


class SourceTestRunRequest(BaseModel):
    tenant_id: Optional[str] = None
    agent_name: Optional[str] = None
    test_ids: list[str] = Field(default_factory=list)
    k: int = Field(default=6, ge=1, le=20)
    pass_threshold: float = Field(default=45.0, ge=0.0, le=100.0)


class TrainingRunStartRequest(BaseModel):
    tenant_id: Optional[str] = None
    source_id: Optional[str] = None
    source_url: Optional[str] = None
    mode: Literal["sync", "train"] = "train"
    agent_names: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


def _to_iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _to_iso(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_iso(v) for v in value]
    return value


def _new_source_id(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")
    if not base:
        base = "source"
    return f"{base[:36]}_{uuid4().hex[:8]}"


def _safe_filename(name: str, fallback: str = "file.bin") -> str:
    cleaned = _SAFE_FILENAME_RE.sub("_", (name or "").strip())
    cleaned = Path(cleaned).name
    cleaned = cleaned.strip("._")
    return cleaned or fallback


def _mask_secret(value: str, *, prefix: int = 7, suffix: int = 4) -> str:
    token = str(value or "").strip()
    if not token:
        return ""
    if len(token) <= prefix + suffix:
        return "*" * len(token)
    return f"{token[:prefix]}...{token[-suffix:]}"


def _resolve_tenant(auth_context: dict[str, Any], requested_tenant: str | None) -> str:
    role = str(auth_context.get("role") or "").strip().lower()
    auth_tenant = str(auth_context.get("tenant_id") or "").strip() or None

    if role == "super_admin":
        tenant = str(requested_tenant or auth_tenant or "").strip()
        if not tenant:
            raise HTTPException(status_code=422, detail="tenant_id is required for super admin context")
        return tenant

    if not auth_tenant:
        raise HTTPException(status_code=403, detail="Tenant context missing for this account")
    if requested_tenant and requested_tenant != auth_tenant:
        raise HTTPException(status_code=403, detail="Cannot access another tenant context")
    return auth_tenant


def _safe_source_url(source_type: str, source_url: str) -> str:
    value = (source_url or "").strip()
    if value:
        return value
    if source_type == "github":
        return "owner/repository"
    if source_type == "mongodb":
        return "mongodb://cluster"
    if source_type == "s3":
        return "s3://bucket/prefix"
    if source_type in {"document", "sql_file"}:
        return "upload://pending"
    if source_type == "supabase":
        return "https://project.supabase.co"
    return "inline://knowledge-source"


def _normalize_mongodb_db_names(mongo_cfg: dict[str, Any]) -> list[str]:
    names: list[str] = []
    raw_names = mongo_cfg.get("db_names")
    if isinstance(raw_names, list):
        names.extend(str(item or "").strip() for item in raw_names)
    elif isinstance(raw_names, str):
        names.extend(item.strip() for item in raw_names.split(","))

    fallback = str(mongo_cfg.get("db_name") or "").strip()
    if fallback:
        names.append(fallback)

    deduped: list[str] = []
    seen: set[str] = set()
    for item in names:
        if not item:
            continue
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def _parse_s3_source_url(source_url: str) -> tuple[str, str]:
    raw = str(source_url or "").strip()
    if not raw or not raw.startswith("s3://"):
        return "", ""
    remainder = raw[5:]
    bucket, _, key = remainder.partition("/")
    return bucket.strip(), key.strip("/")


def _resolve_ui_surface(request: Request) -> str:
    header_surface = str(request.headers.get(_UI_SURFACE_HEADER) or "").strip().lower()
    if header_surface:
        return header_surface

    referer = str(request.headers.get("referer") or "").strip().lower()
    if "/ai-training" in referer:
        return "training_center"
    if "/knowledge-sources" in referer or "/workspace/" in referer and "/sources" in referer:
        return "source_hub"
    return "unknown"


def _enforce_source_hub_write_context(request: Request, *, action: str) -> None:
    surface = _resolve_ui_surface(request)
    if surface == "training_center":
        raise HTTPException(
            status_code=403,
            detail=(
                f"Source {action} is disabled in AI Training Center. "
                "Use Knowledge Source Hub for source management."
            ),
        )


def _normalize_s3_source(
    *,
    config: dict[str, Any] | None,
    source_url: str,
) -> tuple[str, dict[str, Any]]:
    payload = dict(config or {})
    s3_cfg = payload.get("s3") if isinstance(payload.get("s3"), dict) else {}
    s3_cfg = dict(s3_cfg)

    parsed_bucket, parsed_prefix = _parse_s3_source_url(source_url)
    placeholder_source = str(source_url or "").strip() == "s3://bucket/prefix"
    explicit_bucket = str(s3_cfg.get("bucket") or "").strip()
    if placeholder_source and not explicit_bucket:
        raise ValueError("s3.bucket is required for source_type=s3")

    bucket = str(s3_cfg.get("bucket") or parsed_bucket or "").strip().lower()
    if not bucket:
        raise ValueError("s3.bucket is required for source_type=s3")
    if not _S3_BUCKET_RE.match(bucket):
        raise ValueError("Invalid s3.bucket. Use a valid AWS S3 bucket name.")

    prefix = str(s3_cfg.get("prefix") or parsed_prefix or "").strip().strip("/")
    region = str(s3_cfg.get("region") or "").strip()

    include_extensions_raw = s3_cfg.get("include_extensions")
    include_extensions: list[str] = []
    if isinstance(include_extensions_raw, str):
        include_extensions = [item.strip().lower() for item in include_extensions_raw.split(",") if item.strip()]
    elif isinstance(include_extensions_raw, list):
        include_extensions = [str(item or "").strip().lower() for item in include_extensions_raw if str(item or "").strip()]
    include_extensions = [item if item.startswith(".") else f".{item}" for item in include_extensions]
    include_extensions = sorted(set(include_extensions))

    max_files = int(s3_cfg.get("max_files") or 200)
    max_files = max(1, min(2000, max_files))

    max_file_size_bytes = int(s3_cfg.get("max_file_size_bytes") or (2 * 1024 * 1024))
    max_file_size_bytes = max(16 * 1024, min(20 * 1024 * 1024, max_file_size_bytes))

    access_key_id = str(s3_cfg.get("access_key_id") or "").strip()
    secret_access_key = str(s3_cfg.get("secret_access_key") or "").strip()
    session_token = str(s3_cfg.get("session_token") or "").strip()
    if access_key_id and not secret_access_key:
        raise ValueError("s3.secret_access_key is required when s3.access_key_id is provided")

    normalized_s3 = {
        "bucket": bucket,
        "prefix": prefix,
        "region": region or None,
        "include_extensions": include_extensions,
        "max_files": max_files,
        "max_file_size_bytes": max_file_size_bytes,
    }
    if access_key_id:
        normalized_s3["access_key_id"] = access_key_id
    if secret_access_key:
        normalized_s3["secret_access_key"] = secret_access_key
    if session_token:
        normalized_s3["session_token"] = session_token

    payload["s3"] = normalized_s3
    normalized_url = f"s3://{bucket}"
    if prefix:
        normalized_url = f"{normalized_url}/{prefix}"
    return normalized_url, payload


async def _require_run(
    *,
    service: AITrainingService,
    tenant_id: str,
    run_id: str,
) -> dict[str, Any]:
    row = await service.get_run(tenant_id=tenant_id, run_id=run_id)
    if not row:
        raise HTTPException(status_code=404, detail="Run not found")
    return row


async def _require_source(
    *,
    service: AITrainingService,
    tenant_id: str,
    source_id: str,
) -> dict[str, Any]:
    source = await service.get_source(tenant_id=tenant_id, source_id=source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    return source


@router.get("/sources")
async def list_sources(
    tenant_id: str | None = Query(None),
    q: str | None = Query(None),
    source_type: str | None = Query(None),
    limit: int = Query(50, ge=1, le=250),
    skip: int = Query(0, ge=0),
    auth_context: dict = Depends(get_current_auth_context),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    if source_type and source_type not in _ALLOWED_SOURCE_TYPES:
        raise HTTPException(status_code=422, detail=f"Invalid source_type. Allowed: {sorted(_ALLOWED_SOURCE_TYPES)}")
    try:
        await service.recover_stale_syncing_sources(
            tenant_id=effective_tenant,
            requested_by=str(auth_context.get("username") or "system.auto_recover"),
            limit=250,
        )
        response = await service.list_sources(
            tenant_id=effective_tenant,
            q=q,
            source_type=source_type,
            limit=limit,
            skip=skip,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while listing sources: {exc}") from exc

    response["tenant_id"] = effective_tenant
    return _to_iso(response)


@router.post("/mongodb/discover")
async def discover_mongodb_databases(
    payload: MongoDiscoverRequest,
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    raw_mongo_uri = str(payload.mongodb_uri or "").strip()
    if not raw_mongo_uri:
        raise HTTPException(status_code=422, detail="mongodb_uri is required")

    try:
        databases = await service.discover_mongodb_databases(
            mongo_uri=raw_mongo_uri,
            include_system=bool(payload.include_system),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PyMongoError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Database unavailable while discovering MongoDB databases: {exc}",
        ) from exc

    return {
        "tenant_id": effective_tenant,
        "databases": databases,
        "count": len(databases),
    }


@router.post("/sources", status_code=status.HTTP_201_CREATED)
async def create_source(
    payload: SourceCreateRequest,
    request: Request,
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    _enforce_source_hub_write_context(request, action="create")
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="name is required")

    source_type = str(payload.source_type or "").strip().lower()
    if source_type not in _ALLOWED_SOURCE_TYPES:
        raise HTTPException(status_code=422, detail=f"Invalid source_type. Allowed: {sorted(_ALLOWED_SOURCE_TYPES)}")

    source_id = (payload.source_id or "").strip().lower() or _new_source_id(name)
    if not _SOURCE_ID_RE.match(source_id):
        raise HTTPException(status_code=422, detail="source_id must match ^[a-z0-9][a-z0-9_-]{2,63}$")

    requested_by = str(auth_context.get("username") or "system")
    source_url = _safe_source_url(source_type, payload.source_url)
    source_config = payload.config if isinstance(payload.config, dict) else {}
    if source_type == "supabase" and source_url == "https://project.supabase.co":
        raise HTTPException(status_code=422, detail="source_url is required for source_type=supabase")
    if source_type == "mongodb":
        source_config = dict(source_config)
        mongo_cfg = source_config.get("mongodb") if isinstance(source_config.get("mongodb"), dict) else {}
        db_names = _normalize_mongodb_db_names(mongo_cfg)
        if not db_names:
            raise HTTPException(
                status_code=422,
                detail="mongodb.db_name or mongodb.db_names is required for source_type=mongodb",
            )
        raw_mongo_uri = str(source_config.get("mongodb_uri") or source_url or "").strip()
        if not (raw_mongo_uri.startswith("mongodb://") or raw_mongo_uri.startswith("mongodb+srv://")):
            raise HTTPException(status_code=422, detail="mongodb URI must start with mongodb:// or mongodb+srv://")
        normalized_mongo = dict(mongo_cfg)
        normalized_mongo["db_names"] = db_names
        normalized_mongo["db_name"] = db_names[0]
        source_config["mongodb"] = normalized_mongo
        source_config["mongodb_uri"] = raw_mongo_uri
    if source_type == "s3":
        try:
            source_url, source_config = _normalize_s3_source(config=source_config, source_url=source_url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    agent_names = sorted({str(item).strip().lower() for item in payload.agent_names if str(item).strip()})

    existing = await service.get_source(tenant_id=effective_tenant, source_id=source_id)
    if existing:
        raise HTTPException(status_code=409, detail=f"Source '{source_id}' already exists")

    try:
        row = await service.create_source(
            tenant_id=effective_tenant,
            requested_by=requested_by,
            source_id=source_id,
            name=name,
            source_type=source_type,
            source_url=source_url,
            config=source_config,
            agent_names=agent_names,
        )
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=409, detail=f"Source '{source_id}' already exists") from exc
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while creating source: {exc}") from exc

    return {"status": "created", "source": _to_iso(row)}


@router.put("/sources/{source_id}")
async def update_source(
    source_id: str,
    payload: SourceUpdateRequest,
    request: Request,
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    _enforce_source_hub_write_context(request, action="update")
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    source = await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)

    if await service.has_active_runs_for_source(tenant_id=effective_tenant, source_id=source_id):
        raise HTTPException(status_code=409, detail=f"Cannot update source '{source_id}' while run is active")

    source_type = str(source.get("source_type") or "").strip().lower()
    requested_source_type = str(payload.source_type or "").strip().lower()
    if requested_source_type and requested_source_type != source_type:
        raise HTTPException(status_code=422, detail="source_type cannot be changed for an existing source")

    name: str | None = None
    if payload.name is not None:
        name = str(payload.name or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name is required")

    source_url: str | None = None
    if payload.source_url is not None:
        source_url = _safe_source_url(source_type, payload.source_url)

    config_payload: dict[str, Any] | None
    if payload.config is None:
        config_payload = None
    elif isinstance(payload.config, dict):
        config_payload = dict(payload.config)
    else:
        config_payload = {}

    if source_type == "mongodb":
        cfg_payload = config_payload if isinstance(config_payload, dict) else {}
        mongo_cfg = cfg_payload.get("mongodb") if isinstance(cfg_payload.get("mongodb"), dict) else {}
        if mongo_cfg:
            db_names = _normalize_mongodb_db_names(mongo_cfg)
            if not db_names:
                raise HTTPException(
                    status_code=422,
                    detail="mongodb.db_name or mongodb.db_names is required for source_type=mongodb",
                )
            normalized_mongo = dict(mongo_cfg)
            normalized_mongo["db_names"] = db_names
            normalized_mongo["db_name"] = db_names[0]
            cfg_payload["mongodb"] = normalized_mongo
        if payload.config is not None or payload.source_url is not None:
            raw_mongo_uri = str(cfg_payload.get("mongodb_uri") or source_url or source.get("source_url") or "").strip()
            if not (raw_mongo_uri.startswith("mongodb://") or raw_mongo_uri.startswith("mongodb+srv://")):
                raise HTTPException(status_code=422, detail="mongodb URI must start with mongodb:// or mongodb+srv://")
            if cfg_payload is not None:
                cfg_payload["mongodb_uri"] = raw_mongo_uri
        if payload.config is not None:
            config_payload = cfg_payload
    if source_type == "s3" and (payload.config is not None or payload.source_url is not None):
        cfg_payload = config_payload if isinstance(config_payload, dict) else {}
        effective_source_url = str(source_url or source.get("source_url") or "").strip()
        try:
            normalized_source_url, normalized_payload = _normalize_s3_source(
                config=cfg_payload,
                source_url=effective_source_url,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        source_url = normalized_source_url
        if payload.config is not None:
            config_payload = normalized_payload

    agent_names: list[str] | None = None
    if payload.agent_names is not None:
        agent_names = sorted({str(item).strip().lower() for item in payload.agent_names if str(item).strip()})
        if len(agent_names) == 0:
            raise HTTPException(status_code=422, detail="At least one agent must be mapped to source")

    requested_by = str(auth_context.get("username") or "system")
    try:
        row = await service.update_source(
            tenant_id=effective_tenant,
            source_id=source_id,
            requested_by=requested_by,
            name=name,
            source_url=source_url,
            config=config_payload,
            agent_names=agent_names,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while updating source: {exc}") from exc

    if not row:
        raise HTTPException(status_code=404, detail="Source not found")
    return {"status": "updated", "source": _to_iso(row)}


@router.post("/sources/{source_id}/upload")
async def upload_source_files(
    source_id: str,
    request: Request,
    tenant_id: str | None = Form(None),
    files: list[UploadFile] = File(...),
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    _enforce_source_hub_write_context(request, action="upload")
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    source = await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)
    source_type = str(source.get("source_type") or "").strip().lower()
    if source_type not in {"document", "sql_file"}:
        raise HTTPException(status_code=422, detail="File upload is supported only for source_type=document|sql_file")

    if not files:
        raise HTTPException(status_code=422, detail="At least one file is required")

    uploaded_payloads: list[dict[str, Any]] = []
    for idx, file in enumerate(files, start=1):
        safe_name = _safe_filename(file.filename or "", fallback=f"file_{idx}.bin")
        content = await file.read()
        await file.close()
        size = len(content)
        if size <= 0:
            raise HTTPException(status_code=422, detail=f"File '{safe_name}' is empty")
        if source_type == "sql_file" and not safe_name.lower().endswith(".sql"):
            raise HTTPException(status_code=422, detail=f"File '{safe_name}' must be a .sql file for sql_file source")
        if size > _MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File '{safe_name}' exceeds max size of {_MAX_UPLOAD_BYTES // (1024 * 1024)} MB",
            )
        uploaded_payloads.append(
            {
                "filename": safe_name,
                "content": content,
                "content_type": str(file.content_type or "application/octet-stream"),
            }
        )

    requested_by = str(auth_context.get("username") or "system")
    try:
        upload_result = await service.save_uploaded_files(
            tenant_id=effective_tenant,
            source_id=source_id,
            requested_by=requested_by,
            files=uploaded_payloads,
        )
        refreshed_source = await service.get_source(tenant_id=effective_tenant, source_id=source_id)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while storing files: {exc}") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"File storage failed: {exc}") from exc

    return {
        "status": "uploaded",
        "tenant_id": effective_tenant,
        "source": _to_iso(refreshed_source or {}),
        "upload": _to_iso(upload_result),
    }


@router.post("/sources/{source_id}/sync")
async def sync_source(
    source_id: str,
    payload: SourceSyncRequest,
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    requested_by = str(auth_context.get("username") or "system")
    source = await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)

    active_runs = await service.list_runs(
        tenant_id=effective_tenant,
        status="running",
        source_id=source_id,
        limit=2,
        skip=0,
    )
    queued_runs = await service.list_runs(
        tenant_id=effective_tenant,
        status="queued",
        source_id=source_id,
        limit=2,
        skip=0,
    )
    if active_runs.get("items") or queued_runs.get("items"):
        raise HTTPException(status_code=409, detail=f"Source '{source_id}' already has an active run")

    run_id = f"train_{uuid4().hex[:10]}"
    agent_names = sorted({
        str(item).strip().lower()
        for item in (payload.agent_names or source.get("agent_names") or [])
        if str(item).strip()
    })
    metadata = {
        "mode": payload.mode,
        "trigger": "source.sync",
    }
    run = await service.create_run(
        run_id=run_id,
        tenant_id=effective_tenant,
        requested_by=requested_by,
        kind="source.sync",
        source_id=source_id,
        stage="queued",
        agent_names=agent_names,
        metadata=metadata,
    )
    service.start_run_task(
        run_id=run_id,
        tenant_id=effective_tenant,
        requested_by=requested_by,
        source_id=source_id,
        source_url=str(source.get("source_url") or ""),
    )
    return {"status": "queued", "run": _to_iso(run)}


@router.delete("/sources/{source_id}")
async def delete_source(
    source_id: str,
    request: Request,
    tenant_id: str | None = Query(None),
    delete_files: bool = Query(True),
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    _enforce_source_hub_write_context(request, action="delete")
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)
    if await service.has_active_runs_for_source(tenant_id=effective_tenant, source_id=source_id):
        raise HTTPException(status_code=409, detail=f"Cannot delete source '{source_id}' while run is active")

    result = await service.delete_source(
        tenant_id=effective_tenant,
        source_id=source_id,
        requested_by=str(auth_context.get("username") or "system"),
        delete_files=delete_files,
    )
    return {"status": "deleted", "result": _to_iso(result)}


@router.get("/sources/{source_id}/documents")
async def list_source_documents(
    source_id: str,
    tenant_id: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    skip: int = Query(0, ge=0),
    auth_context: dict = Depends(get_current_auth_context),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)
    try:
        response = await service.list_documents(
            tenant_id=effective_tenant,
            source_id=source_id,
            limit=limit,
            skip=skip,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while listing documents: {exc}") from exc

    response["tenant_id"] = effective_tenant
    return _to_iso(response)


@router.get("/sources/{source_id}/documents/{document_id}/preview")
async def get_source_document_preview(
    source_id: str,
    document_id: str,
    tenant_id: str | None = Query(None),
    max_chars: int = Query(6000, ge=200, le=20000),
    auth_context: dict = Depends(get_current_auth_context),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)
    try:
        preview = await service.get_document_preview(
            tenant_id=effective_tenant,
            source_id=source_id,
            document_id=document_id,
            max_chars=max_chars,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while loading preview: {exc}") from exc

    if not preview:
        raise HTTPException(status_code=404, detail="Document not found")

    preview["tenant_id"] = effective_tenant
    return _to_iso(preview)


@router.get("/sources/{source_id}/tests")
async def list_source_tests(
    source_id: str,
    tenant_id: str | None = Query(None),
    agent_name: str | None = Query(None),
    limit: int = Query(120, ge=1, le=250),
    skip: int = Query(0, ge=0),
    auth_context: dict = Depends(get_current_auth_context),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)
    normalized_agent = str(agent_name or "").strip().lower() or None
    try:
        response = await service.list_source_test_cases(
            tenant_id=effective_tenant,
            source_id=source_id,
            agent_name=normalized_agent,
            limit=limit,
            skip=skip,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while listing tests: {exc}") from exc
    response["tenant_id"] = effective_tenant
    return _to_iso(response)


@router.post("/sources/{source_id}/tests/generate")
async def generate_source_tests(
    source_id: str,
    payload: SourceTestGenerateRequest,
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    source = await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)
    agent_name = str(payload.agent_name or "").strip().lower()
    if not agent_name:
        raise HTTPException(status_code=422, detail="agent_name is required")

    mapped_agents = sorted({
        str(item).strip().lower()
        for item in (source.get("agent_names") or [])
        if str(item).strip()
    })
    if mapped_agents and agent_name not in mapped_agents:
        raise HTTPException(
            status_code=422,
            detail=f"Agent '{agent_name}' is not mapped to source '{source_id}'. Mapped agents: {mapped_agents}",
        )

    try:
        response = await service.generate_source_test_cases(
            tenant_id=effective_tenant,
            source_id=source_id,
            source_name=str(source.get("name") or source_id),
            source_type=str(source.get("source_type") or "unknown").strip().lower(),
            agent_name=agent_name,
            requested_by=str(auth_context.get("username") or "system"),
            max_cases=int(payload.max_cases),
            include_boundary=bool(payload.include_boundary),
            replace_existing=bool(payload.replace_existing),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while generating tests: {exc}") from exc

    response["tenant_id"] = effective_tenant
    return _to_iso(response)


@router.post("/sources/{source_id}/tests/run")
async def run_source_tests(
    source_id: str,
    payload: SourceTestRunRequest,
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    source = await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)
    requested_by = str(auth_context.get("username") or "system")

    mapped_agents = sorted({
        str(item).strip().lower()
        for item in (source.get("agent_names") or [])
        if str(item).strip()
    })
    requested_agent = str(payload.agent_name or "").strip().lower() or None
    if requested_agent and mapped_agents and requested_agent not in mapped_agents:
        raise HTTPException(
            status_code=422,
            detail=f"Agent '{requested_agent}' is not mapped to source '{source_id}'. Mapped agents: {mapped_agents}",
        )
    effective_agent = requested_agent or (mapped_agents[0] if mapped_agents else None)

    try:
        response = await service.run_source_test_suite(
            tenant_id=effective_tenant,
            source_id=source_id,
            requested_by=requested_by,
            agent_name=effective_agent,
            test_ids=payload.test_ids,
            k=int(payload.k),
            pass_threshold=float(payload.pass_threshold),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while running tests: {exc}") from exc

    response["tenant_id"] = effective_tenant
    response["source_id"] = source_id
    response["agent_name"] = effective_agent
    return _to_iso(response)


@router.post("/runs/start")
async def start_run(
    payload: TrainingRunStartRequest,
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    requested_by = str(auth_context.get("username") or "system")

    source_id = (payload.source_id or "").strip() or None
    source_url = (payload.source_url or "").strip()
    source: dict[str, Any] | None = None
    if source_id:
        source = await _require_source(service=service, tenant_id=effective_tenant, source_id=source_id)
        source_url = str(source.get("source_url") or source_url)

    if not source_url:
        source_url = "inline://training-run"

    run_id = f"train_{uuid4().hex[:10]}"
    run = await service.create_run(
        run_id=run_id,
        tenant_id=effective_tenant,
        requested_by=requested_by,
        kind="training.run",
        source_id=source_id,
        stage="queued",
        agent_names=sorted({str(item).strip().lower() for item in payload.agent_names if str(item).strip()}),
        metadata={
            "mode": payload.mode,
            **(payload.metadata or {}),
        },
    )
    service.start_run_task(
        run_id=run_id,
        tenant_id=effective_tenant,
        requested_by=requested_by,
        source_id=source_id,
        source_url=source_url,
    )
    return {"status": "queued", "run": _to_iso(run)}


@router.post("/runs/{run_id}/stop")
async def stop_run(
    run_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(require_write_access),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    await _require_run(service=service, tenant_id=effective_tenant, run_id=run_id)
    updated = await service.request_stop(
        tenant_id=effective_tenant,
        run_id=run_id,
        requested_by=str(auth_context.get("username") or "system"),
    )
    row = updated or {}
    return {"status": str(row.get("status") or "cancelled"), "run": _to_iso(row)}


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(get_current_auth_context),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    run = await _require_run(service=service, tenant_id=effective_tenant, run_id=run_id)
    return {"run": _to_iso(run)}


@router.get("/runs")
async def list_runs(
    tenant_id: str | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    source_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=250),
    skip: int = Query(0, ge=0),
    auth_context: dict = Depends(get_current_auth_context),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    if status_filter and status_filter not in _RUN_STATES:
        raise HTTPException(status_code=422, detail=f"Invalid status. Allowed: {sorted(_RUN_STATES)}")
    response = await service.list_runs(
        tenant_id=effective_tenant,
        status=status_filter,
        source_id=source_id,
        limit=limit,
        skip=skip,
    )
    response["tenant_id"] = effective_tenant
    return _to_iso(response)


@router.get("/runtime/environment")
async def get_runtime_environment(
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(get_current_auth_context),
    service: AITrainingService = Depends(get_ai_training_service),
    tenant_settings_service: TenantSettingsService = Depends(get_tenant_settings_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    try:
        tenant_settings = await tenant_settings_service.get_settings(tenant_id=effective_tenant)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable while loading tenant settings: {exc}") from exc

    ai_runtime = tenant_settings.get("ai_runtime") if isinstance(tenant_settings.get("ai_runtime"), dict) else {}
    payload = service.get_runtime_environment(
        tenant_id=effective_tenant,
        tenant_runtime=ai_runtime,
    )
    openai_key = str(settings.OPENAI_API_KEY or "").strip()
    github_token = str(settings.GITHUB_TOKEN or "").strip()
    payload["providers"]["openai_configured"] = bool(openai_key)
    payload["providers"]["github_configured"] = bool(github_token)
    if str(auth_context.get("role") or "").strip().lower() == "super_admin":
        payload["providers"]["openai_key_hint"] = _mask_secret(openai_key) if openai_key else None
        payload["providers"]["runtime_reload_note"] = "If key changed recently, restart backend process to reload env."
    return _to_iso(payload)


@router.get("/runs/{run_id}/stream")
async def stream_run(
    run_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict = Depends(get_current_auth_context_optional),
    service: AITrainingService = Depends(get_ai_training_service),
):
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    await _require_run(service=service, tenant_id=effective_tenant, run_id=run_id)

    async def _event_stream():
        last_payload = ""
        keep_alive_ticks = 0
        while True:
            row = await service.get_run(tenant_id=effective_tenant, run_id=run_id)
            if not row:
                yield "event: error\ndata: {\"message\":\"Run not found\"}\n\n"
                break

            payload = _to_iso(row)
            encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
            if encoded != last_payload:
                yield f"event: run\ndata: {encoded}\n\n"
                last_payload = encoded
                keep_alive_ticks = 0
            else:
                keep_alive_ticks += 1
                if keep_alive_ticks >= 15:
                    yield "event: ping\ndata: {}\n\n"
                    keep_alive_ticks = 0

            if str(row.get("status") or "") in AITrainingService.TERMINAL_STATES:
                yield "event: end\ndata: {}\n\n"
                break
            await asyncio.sleep(1)

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
