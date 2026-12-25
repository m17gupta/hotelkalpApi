"""Server-local multi-tenant file storage and migration to Cloudinary."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import cloudinary.uploader
from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings

# Matches main.py: application.mount("/public", StaticFiles(directory=public_dir), name="public")
PUBLIC_DIR = Path(__file__).resolve().parents[1] / "public"
UPLOADS_DIR = PUBLIC_DIR / "uploads"

_SKIP_TRANSFER_COLLECTIONS = {
    "media",
    "media_private_payloads",
    "audit_events",
    "business_media_credentials",
}


def safe_tenant_slug(tenant_slug: str | None) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", (tenant_slug or "").strip().lower()).strip("-")
    return cleaned or "default"


def safe_subpath(value: str | None) -> str:
    if not value:
        return ""
    parts = [re.sub(r"[^a-zA-Z0-9_-]+", "_", part).strip("_") for part in value.replace("\\", "/").split("/")]
    return "/".join(p for p in parts if p and p not in {".", ".."})


def _is_local_host(host: str) -> bool:
    hostname = host.split(":", 1)[0].strip().lower()
    return hostname in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def resolve_public_base_url(request: Request | None, settings: Settings) -> str:
    if request is not None:
        forwarded_proto = request.headers.get("x-forwarded-proto")
        forwarded_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        if forwarded_host:
            host = forwarded_host.split(",")[0].strip()
            if _is_local_host(host):
                proto = (forwarded_proto or request.url.scheme or "http").split(",")[0].strip()
            else:
                proto = (forwarded_proto or request.url.scheme or "https").split(",")[0].strip()
            return f"{proto}://{host}".rstrip("/")
        return str(request.base_url).rstrip("/")

    env_name = (getattr(settings, "env", "") or "").strip().lower()
    env_id = (getattr(settings, "environment_id", "") or "").strip().lower()
    if env_name in {"development", "dev", "local"} or env_id.startswith("local"):
        return "http://127.0.0.1:8000"
    return (settings.public_api_url or "http://127.0.0.1:8000").rstrip("/")


def save_tenant_file(
    *,
    tenant_slug: str | None,
    content: bytes,
    filename: str,
    ext: str,
    foldername: str | None = None,
    request: Request | None = None,
    settings: Settings,
) -> dict[str, str]:
    slug = safe_tenant_slug(tenant_slug)
    sub = safe_subpath(foldername)
    clean_ext = re.sub(r"[^a-zA-Z0-9]+", "", (ext or "").lower()) or "bin"
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", filename).strip("_") or uuid4().hex

    target_dir = UPLOADS_DIR / slug
    if sub:
        target_dir = target_dir / sub
    target_dir.mkdir(parents=True, exist_ok=True)

    disk_name = f"{stem}.{clean_ext}"
    target_path = target_dir / disk_name
    if target_path.exists():
        disk_name = f"{stem}_{uuid4().hex[:8]}.{clean_ext}"
        target_path = target_dir / disk_name

    target_path.write_bytes(content)

    rel_parts = [slug]
    if sub:
        rel_parts.append(sub)
    rel_parts.append(disk_name)
    rel_path = "/".join(rel_parts)

    base_url = resolve_public_base_url(request, settings)
    full_url = f"{base_url}/api/media/files/{rel_path}"
    return {
        "url": full_url,
        "storagePath": rel_path,
        "diskFilename": disk_name,
    }


_LOCAL_URL_MARKERS = ("/api/media/files/", "/public/uploads/")


def _extract_rel_path(storage_path: str | None, url: str | None) -> str:
    rel = (storage_path or "").strip()
    if rel:
        return rel
    if url:
        parsed = urlparse(url)
        for marker in _LOCAL_URL_MARKERS:
            if marker in parsed.path:
                return parsed.path.split(marker, 1)[1]
    return ""


def resolve_upload_file_path(rel_path: str) -> Path | None:
    """Resolve a relative upload path safely inside UPLOADS_DIR if it exists as a file."""
    if not rel_path:
        return None
    uploads_root = UPLOADS_DIR.resolve()
    candidate = (UPLOADS_DIR / rel_path.lstrip("/")).resolve()
    try:
        candidate.relative_to(uploads_root)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def delete_server_file(storage_path: str | None, url: str | None = None) -> bool:
    rel = _extract_rel_path(storage_path, url)
    candidate = resolve_upload_file_path(rel)
    if candidate is None:
        return False
    candidate.unlink()
    return True


def local_path_from_record(storage_path: str | None, url: str | None) -> Path | None:
    rel = _extract_rel_path(storage_path, url)
    return resolve_upload_file_path(rel)


async def resolve_media_provider(db, get_cloudinary_config, *, tenant_id=None) -> tuple[str, dict[str, str]]:
    """Return ('cloudinary', config) when explicitly active & configured, else ('local', {})."""
    query = {'tenant.id':str(tenant_id)} if tenant_id else {}
    v2_doc = await db["business_blueprints_v2"].find_one(query, {"integrations.media": 1})
    v2_media = ((v2_doc or {}).get("integrations") or {}).get("media") or {}

    explicit_provider = (
        v2_media.get("provider")
        or v2_media.get("selectedProvider")
        or ""
    ).strip().lower()

    if explicit_provider == "local":
        return "local", {}

    try:
        config = await get_cloudinary_config(db)
        return "cloudinary", config
    except HTTPException:
        return "local", {}


def _replace_urls_recursive(value: Any, url_map: dict[str, str]) -> tuple[Any, bool]:
    if isinstance(value, str):
        if value in url_map:
            return url_map[value], True
        changed = False
        updated = value
        for old_url, new_url in url_map.items():
            if old_url in updated:
                updated = updated.replace(old_url, new_url)
                changed = True
        return updated, changed
    if isinstance(value, list):
        changed = False
        out = []
        for item in value:
            new_item, item_changed = _replace_urls_recursive(item, url_map)
            out.append(new_item)
            changed = changed or item_changed
        return out, changed
    if isinstance(value, dict):
        changed = False
        out = {}
        for k, v in value.items():
            new_v, v_changed = _replace_urls_recursive(v, url_map)
            out[k] = new_v
            changed = changed or v_changed
        return out, changed
    return value, False


def _collect_local_urls(value: Any, slug: str, found: set[str]) -> None:
    markers = (f"/api/media/files/{slug}/", f"/public/uploads/{slug}/")
    if isinstance(value, str):
        if any(marker in value for marker in markers):
            found.add(value)
    elif isinstance(value, list):
        for item in value:
            _collect_local_urls(item, slug, found)
    elif isinstance(value, dict):
        for v in value.values():
            _collect_local_urls(v, slug, found)


async def count_server_storage_assets(db, tenant_slug: str | None) -> int:
    slug = safe_tenant_slug(tenant_slug)
    media_count = await db["media"].count_documents({
        "$or": [
            {"providerKind": "server_storage"},
            {"url": {"$regex": r"/(api/media/files|public/uploads)/"}},
        ]
    })
    if media_count > 0:
        return int(media_count)
    tenant_dir = UPLOADS_DIR / slug
    if tenant_dir.is_dir():
        return sum(1 for p in tenant_dir.rglob("*") if p.is_file())
    return 0


async def transfer_server_files_to_cloudinary(
    *,
    db,
    tenant_slug: str | None,
    cloudinary_config: dict[str, str],
) -> dict[str, Any]:
    slug = safe_tenant_slug(tenant_slug)
    docs = await db["media"].find({
        "$or": [
            {"providerKind": "server_storage"},
            {"url": {"$regex": r"/(api/media/files|public/uploads)/"}},
        ]
    }).to_list(length=2000)

    url_map: dict[str, str] = {}
    transferred = 0
    failed: list[dict[str, str]] = []
    files_to_unlink: list[Path] = []

    for doc in docs:
        old_url = str(doc.get("url") or "")
        file_path = local_path_from_record(doc.get("storagePath"), old_url)
        if file_path is None:
            failed.append({"id": str(doc.get("_id")), "reason": "Local file missing on server"})
            continue

        folder = safe_subpath(doc.get("foldername"))
        stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(doc.get("filename") or file_path.stem)).strip("_") or file_path.stem
        public_id = f"{slug}/{folder}/{stem}" if folder else f"{slug}/{stem}"

        try:
            content = file_path.read_bytes()
            uploaded = await run_in_threadpool(
                cloudinary.uploader.upload,
                content,
                cloud_name=cloudinary_config["cloudName"],
                api_key=cloudinary_config["apiKey"],
                api_secret=cloudinary_config["apiSecret"],
                resource_type="auto",
                public_id=public_id,
                overwrite=False,
            )
            new_url = uploaded.get("secure_url") or uploaded.get("url")
            if not new_url:
                failed.append({"id": str(doc.get("_id")), "reason": "Cloudinary returned empty URL"})
                continue

            await db["media"].update_one(
                {"_id": doc["_id"]},
                {
                    "$set": {
                        "url": new_url,
                        "providerKind": "cloudinary",
                        "providerId": uploaded.get("public_id", public_id),
                    },
                    "$unset": {"storagePath": ""},
                },
            )
            if old_url:
                url_map[old_url] = new_url
            files_to_unlink.append(file_path)
            transferred += 1
        except Exception as exc:
            failed.append({"id": str(doc.get("_id")), "reason": str(exc)})

    # Also scan other tenant collections for any unindexed local upload URLs
    collection_names = await db.list_collection_names()
    extra_urls: set[str] = set()
    for coll_name in collection_names:
        if coll_name in _SKIP_TRANSFER_COLLECTIONS or coll_name.startswith("system."):
            continue
        cursor = db[coll_name].find({})
        async for row in cursor:
            _collect_local_urls(row, slug, extra_urls)

    for extra_url in extra_urls:
        if extra_url in url_map:
            continue
        file_path = local_path_from_record(None, extra_url)
        if file_path is None:
            continue
        try:
            content = file_path.read_bytes()
            uploaded = await run_in_threadpool(
                cloudinary.uploader.upload,
                content,
                cloud_name=cloudinary_config["cloudName"],
                api_key=cloudinary_config["apiKey"],
                api_secret=cloudinary_config["apiSecret"],
                resource_type="auto",
                public_id=f"{slug}/{file_path.stem}_{uuid4().hex[:6]}",
                overwrite=False,
            )
            new_url = uploaded.get("secure_url") or uploaded.get("url")
            if new_url:
                url_map[extra_url] = new_url
                files_to_unlink.append(file_path)
                transferred += 1
        except Exception as exc:
            failed.append({"url": extra_url, "reason": str(exc)})

    updated_references = 0
    if url_map:
        for coll_name in collection_names:
            if coll_name in _SKIP_TRANSFER_COLLECTIONS or coll_name.startswith("system."):
                continue
            cursor = db[coll_name].find({})
            async for row in cursor:
                row_id = row.get("_id")
                updated_fields: dict[str, Any] = {}
                for k, v in row.items():
                    if k == "_id":
                        continue
                    new_v, changed = _replace_urls_recursive(v, url_map)
                    if changed:
                        updated_fields[k] = new_v
                if updated_fields:
                    await db[coll_name].update_one({"_id": row_id}, {"$set": updated_fields})
                    updated_references += 1

    for path in files_to_unlink:
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass

    return {
        "transferred": transferred,
        "updatedReferences": updated_references,
        "failed": failed,
        "success": len(failed) == 0 or transferred > 0,
    }
