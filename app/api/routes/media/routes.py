import re
from uuid import uuid4
from datetime import datetime, UTC
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File, Form, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.core.authz import require_permission
from app.core.allocation_authz import require_business_module
from app.core.security import SessionContext
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.services import media_assets
from app.db.mongo_serialization import serialize_mongo
from bson import ObjectId
from cryptography.fernet import Fernet
import cloudinary
import cloudinary.uploader
import cloudinary.api

router = APIRouter()
require_media_module = require_business_module("media.workspace")

MEDIA_READ_PERMISSION = "media.assets.read"
MEDIA_MANAGE_PERMISSION = "media.assets.manage"
MEDIA_CIPHER = Fernet("z0lI1j4f2G5A4uXzM8x2nJ6V9kQ0cR7wYp3Fh8sTgUQ=")


class MediaMetadataUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str | None = Field(default=None, max_length=255)
    altText: str | None = Field(default=None, max_length=500)
    foldername: str | None = Field(default=None, max_length=255)
    isWatermark: bool | None = None
    tags: list[str] | None = Field(default=None, max_length=20)

    @field_validator('tags')
    @classmethod
    def normalize_tags(cls, value):
        if value is None:
            return value
        result = list(dict.fromkeys(tag.strip() for tag in value if tag.strip()))
        if any(len(tag) > 40 for tag in result):
            raise ValueError('Tags must be at most 40 characters each.')
        return result

    @field_validator("filename", "altText", "foldername")
    @classmethod
    def normalize_text(cls, value: str | None, info):
        if value is None:
            return value
        normalized = value.strip()
        if info.field_name == "filename" and not normalized:
            raise ValueError("filename cannot be empty")
        return normalized


def _decrypt_config_value(value: str | None) -> str:
    if not value:
        return ""
    try:
        return MEDIA_CIPHER.decrypt(value.encode()).decode()
    except Exception:
        return value


def _pick_config_value(config: dict, *keys: str) -> str:
    for key in keys:
        value = config.get(key)
        if value:
            return str(value)
    cloudinary_config = config.get("cloudinary")
    if isinstance(cloudinary_config, dict):
        for key in keys:
            value = cloudinary_config.get(key)
            if value:
                return str(value)
    return ""


import logging
logger = logging.getLogger(__name__)


async def _get_cloudinary_config(db, *, allow_shared: bool = True, tenant_id=None) -> dict[str, str]:
    private = await db["business_media_credentials"].find_one({"_id": "cloudinary"})
    if private:
        # An operator-installed account link is never accepted from client forms.
        # Resolve at most one hop, keeping each business's asset paths separate.
        if private.get("accountSourceDatabase"):
            if not allow_shared:
                raise HTTPException(409, "Media account links must resolve directly to an account.")
            source = get_runtime_motor_database(get_settings(), database_name=private["accountSourceDatabase"])
            return await _get_cloudinary_config(source, allow_shared=False)
        from app.services.bizcred import _decrypt_value
        return {"cloudName": private["cloudName"], "apiKey": _decrypt_value(private["apiKey"]), "apiSecret": _decrypt_value(private["apiSecret"])}
    v2_doc = await db["business_blueprints_v2"].find_one(
        {'tenant.id':str(tenant_id)} if tenant_id else {},
        {"integrations.media": 1},
    )
    media_config = ((v2_doc or {}).get("integrations") or {}).get("media")
    if isinstance(media_config, dict) and (media_config.get("provider") or media_config.get("selectedProvider")) == "cloudinary":
        cloud_name = _pick_config_value(media_config, "cloudName", "cloud_name")
        api_key = _pick_config_value(media_config, "apiKey", "api_key")
        api_secret = _pick_config_value(media_config, "apiSecret", "api_secret")
        if cloud_name and api_key and api_secret:
            return {
                "cloudName": cloud_name,
                "apiKey": _decrypt_config_value(api_key),
                "apiSecret": _decrypt_config_value(api_secret),
            }

    raise HTTPException(status_code=400, detail="Media provider configuration missing.")


@router.post("")
@router.post("/")
async def upload(
    request: Request,
    files: list[UploadFile] = File(...),
    name: list[str] = Form(...),
    altText: list[str] = Form(...),
    foldername: list[str] = Form(...),
    isWatermark: list[str] = Form(default=[]),
    uploadWithWatermark: str = Form(default="false"),
    tags: list[str] = Form(default=[]),
    session: SessionContext = Depends(require_permission(MEDIA_MANAGE_PERMISSION)),
    _allocation: SessionContext = Depends(require_media_module),
):
    from app.services.server_storage import resolve_media_provider, save_tenant_file

    if len(tags)>20 or any(len(tag.strip())>40 for tag in tags):
        raise HTTPException(422, 'Use at most 20 tags of 40 characters each.')
    tags=list(dict.fromkeys(tag.strip() for tag in tags if tag.strip()))

    settings = get_settings()
    tenant_db_name = session.tenant_db_name or ""
    tenant_slug = session.tenant_slug or session.tenant_id or "default"
    db = get_runtime_motor_database(settings, database_name=tenant_db_name)
    provider, media_config = await resolve_media_provider(db, _get_cloudinary_config)

    watermark_public_id = None
    if provider == "cloudinary" and uploadWithWatermark == "true":
        watermark_item = await db["media"].find_one({"isWatermark": True})
        if watermark_item:
            wm_folder = watermark_item.get("foldername", "")
            wm_filename = watermark_item.get("filename", "")
            wm_ext = watermark_item.get("type", "")
            if wm_ext not in ("svg", "ico"):
                wm_name_no_ext = wm_filename.rsplit(".", 1)[0] if "." in wm_filename else wm_filename
                raw_public_id = f"{wm_folder}/{wm_name_no_ext}" if wm_folder else wm_name_no_ext
                watermark_public_id = raw_public_id.replace("/", ":")

    uploaded_files = []
    wm_list = isWatermark + ["false"] * (len(files) - len(isWatermark))

    for file, n, at, fn, is_wm in zip(files, name, altText, foldername, wm_list):
        ext = file.filename.split(".")[-1] if file.filename and "." in file.filename else "bin"
        filename = re.sub(r"[^a-zA-Z0-9_-]+", "_", n).strip("_") or f"{uuid4()}"

        if provider == "local":
            content = await file.read()
            saved = save_tenant_file(
                tenant_slug=tenant_slug,
                content=content,
                filename=filename,
                ext=ext,
                foldername=fn,
                request=request,
                settings=settings,
            )
            uploaded_files.append({
                "url": saved["url"],
                "storagePath": saved["storagePath"],
                "providerKind": "server_storage",
                "tenantSlug": tenant_slug,
                "alt": at,
                "foldername": fn,
                "filename": filename,
                "size": len(content),
                "type": ext,
                "isWatermark": is_wm == "true",
                "createdAt": datetime.now(tz=UTC),
                "updatedAt": datetime.now(tz=UTC),
            })
            continue

        is_vector_or_icon = ext in ["svg", "ico", "png"]

        upload_options = {
            "public_id": f"{fn}/{filename}" if fn else filename,
            "folder": fn if fn else None,
            "tags": fn if fn else None,
            "cloud_name": media_config["cloudName"],
            "api_key": media_config["apiKey"],
            "api_secret": media_config["apiSecret"],
        }
        if not is_vector_or_icon:
            upload_options.update({"format": "webp", "quality": "60"})
            if watermark_public_id:
                upload_options["transformation"] = [{"overlay": watermark_public_id, "width": 150, "gravity": "north_west", "opacity": 40, "x": 20, "y": 20}]

        try:
            result = cloudinary.uploader.upload(file.file, **upload_options)
            uploaded_files.append({
                "url": result["url"],
                "providerKind": "cloudinary",
                "alt": at, "foldername": fn,
                "filename": filename, "size": file.size, "type": ext,
                "isWatermark": is_wm == "true",
                "createdAt": datetime.now(tz=UTC), "updatedAt": datetime.now(tz=UTC),
            })
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Cloudinary upload failed: {str(e)}")

    if not uploaded_files:
        return {"data": [], "success": True, "message": "No files were uploaded"}

    for uploaded in uploaded_files:
        uploaded['tags']=tags
    result = await db["media"].insert_many(uploaded_files)
    uploads = await db["media"].find({"_id": {"$in": result.inserted_ids}}).to_list(length=1000)
    return {"data": serialize_mongo(uploads), "success": True}


@router.get("")
@router.get("/")
async def get_all_media(
    session: SessionContext = Depends(require_permission(MEDIA_READ_PERMISSION)),
    _allocation: SessionContext = Depends(require_media_module),
):
    tenant_db_name = session.tenant_db_name or ""
    db = get_runtime_motor_database(get_settings(), database_name=tenant_db_name)
    media = await db["media"].find({"visibility": {"$ne": "private"}, "category": {"$ne": "customer"}}).sort("createdAt", -1).to_list(length=1000)
    return {"data": serialize_mongo(media), "success": True}


@router.get('/library')
async def business_image_library(
    cursor: str = Query('', max_length=2048),
    source: str = Query('all', pattern='^(all|cms)$'),
    search: str = Query('', max_length=150),
    limit: int = Query(40, ge=1, le=80),
    session: SessionContext = Depends(require_permission(MEDIA_READ_PERMISSION)),
    _allocation: SessionContext = Depends(require_media_module),
):
    from app.services.business_image_library import read_library
    db=get_runtime_motor_database(get_settings(),database_name=session.tenant_db_name)
    return await read_library(db,session,cursor=cursor,source=source,search=search.strip(),limit=limit)


@router.get("/details")
async def get_details(
    session: SessionContext = Depends(require_permission(MEDIA_READ_PERMISSION)),
    _allocation: SessionContext = Depends(require_media_module),
):
    from app.services.server_storage import count_server_storage_assets, resolve_media_provider

    tenant_db_name = session.tenant_db_name or ""
    db = get_runtime_motor_database(get_settings(), database_name=tenant_db_name)
    provider, media_config = await resolve_media_provider(db, _get_cloudinary_config)
    server_count = await count_server_storage_assets(db, session.tenant_slug or session.tenant_id)
    if provider == "local":
        return {
            "data": {
                "provider": "local",
                "serverStorageCount": server_count,
                "cloudinaryConfigured": False,
            },
            "success": True,
        }

    result = cloudinary.api.usage(
        cloud_name=media_config["cloudName"],
        api_key=media_config["apiKey"],
        api_secret=media_config["apiSecret"],
    )
    return {
        "data": {
            **(result if isinstance(result, dict) else {}),
            "provider": "cloudinary",
            "serverStorageCount": server_count,
            "cloudinaryConfigured": True,
        },
        "success": True,
    }


@router.get("/transfer-status")
async def get_transfer_status(
    session: SessionContext = Depends(require_permission(MEDIA_READ_PERMISSION)),
    _allocation: SessionContext = Depends(require_media_module),
):
    from app.services.server_storage import count_server_storage_assets

    tenant_db_name = session.tenant_db_name or ""
    db = get_runtime_motor_database(get_settings(), database_name=tenant_db_name)
    server_count = await count_server_storage_assets(db, session.tenant_slug or session.tenant_id)
    cloudinary_configured = False
    try:
        await _get_cloudinary_config(db)
        cloudinary_configured = True
    except HTTPException:
        pass
    return {
        "serverStorageCount": server_count,
        "cloudinaryConfigured": cloudinary_configured,
        "success": True,
    }


@router.post("/transfer-to-cloudinary")
async def transfer_to_cloudinary(
    session: SessionContext = Depends(require_permission(MEDIA_MANAGE_PERMISSION)),
    _allocation: SessionContext = Depends(require_media_module),
):
    from app.services.server_storage import transfer_server_files_to_cloudinary

    tenant_db_name = session.tenant_db_name or ""
    db = get_runtime_motor_database(get_settings(), database_name=tenant_db_name)
    media_config = await _get_cloudinary_config(db)
    result = await transfer_server_files_to_cloudinary(
        db=db,
        tenant_slug=session.tenant_slug or session.tenant_id,
        cloudinary_config=media_config,
    )
    return result


@router.get("/files/{file_path:path}", include_in_schema=False)
async def serve_uploaded_file(file_path: str):
    """Serve locally stored tenant media files over the standard /api/media/files route."""
    from app.services.server_storage import resolve_upload_file_path

    candidate = resolve_upload_file_path(file_path)
    if candidate is None:
        raise HTTPException(status_code=404, detail="Media file not found")
    return FileResponse(candidate)


@router.put("/{id}")
async def update_media(
    id: str,
    name: list[str] = Form(...),
    altText: list[str] = Form(...),
    foldername: list[str] = Form(...),
    session: SessionContext = Depends(require_permission(MEDIA_MANAGE_PERMISSION)),
    _allocation: SessionContext = Depends(require_media_module),
):
    tenant_db_name = session.tenant_db_name or ""
    db = get_runtime_motor_database(get_settings(), database_name=tenant_db_name)
    media = await db["media"].find_one({"_id": ObjectId(id), "visibility": {"$ne": "private"}, "category": {"$ne": "customer"}})
    if not media:
        raise HTTPException(status_code=404, detail="Media not found")

    update_data = {
        "alt": altText[0] if altText else media.get("alt", ""),
        "foldername": foldername[0] if foldername else media.get("foldername", ""),
        "filename": name[0] if name else media.get("filename", ""),
        "updatedAt": datetime.now(tz=UTC),
    }
    await db["media"].update_one({"_id": ObjectId(id)}, {"$set": update_data})
    updated = await db["media"].find_one({"_id": ObjectId(id)})
    return {"data": serialize_mongo(updated), "success": True}


@router.patch("/{id}")
async def update_media_metadata(
    id: str,
    payload: MediaMetadataUpdate,
    session: SessionContext = Depends(require_permission(MEDIA_MANAGE_PERMISSION)),
    _allocation: SessionContext = Depends(require_media_module),
):
    if not payload.model_fields_set:
        raise HTTPException(status_code=422, detail="At least one media metadata field is required")

    tenant_db_name = session.tenant_db_name or ""
    updated = await media_assets.update_metadata(
        get_settings(),
        database_name=tenant_db_name,
        media_id=id,
        changes=payload.model_dump(exclude_unset=True),
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Media not found")
    return {"data": serialize_mongo(updated), "success": True}


@router.delete("/{id}")
async def delete_media(
    id: str,
    session: SessionContext = Depends(require_permission(MEDIA_MANAGE_PERMISSION)),
    _allocation: SessionContext = Depends(require_media_module),
):
    tenant_db_name = session.tenant_db_name or ""
    db = get_runtime_motor_database(get_settings(), database_name=tenant_db_name)
    media = await db["media"].find_one({"_id": ObjectId(id), "visibility": {"$ne": "private"}, "category": {"$ne": "customer"}})
    if not media:
        raise HTTPException(status_code=404, detail="Media not found")

    from app.services.server_storage import delete_server_file

    media_url = str(media.get("url") or "")
    if media.get("providerKind") == "server_storage" or media.get("storagePath") or "/api/media/files/" in media_url or "/public/uploads/" in media_url:
        delete_server_file(media.get("storagePath"), media.get("url"))
        await db["media"].delete_one({"_id": ObjectId(id)})
        return {"data": id, "success": True}

    media_config = await _get_cloudinary_config(db)

    foldername = media.get("foldername", "")
    filename = media.get("filename", "")
    ext = media.get("type", "")
    public_id = f"{foldername}/{filename.rsplit('.', 1)[0]}" if foldername else filename.rsplit('.', 1)[0]

    result = cloudinary.uploader.destroy(
        public_id, cloud_name=media_config["cloudName"],
        api_key=media_config["apiKey"], api_secret=media_config["apiSecret"],
    )

    if result.get("result") == "ok":
        await db["media"].delete_one({"_id": ObjectId(id)})
        return {"data": id, "success": True}

    if result.get("result") == "not found":
        public_id = f"{public_id}.{ext}"
        result = cloudinary.uploader.destroy(
            public_id, cloud_name=media_config["cloudName"],
            api_key=media_config["apiKey"], api_secret=media_config["apiSecret"],
        )

    if result.get("result") == "ok":
        await db["media"].delete_one({"_id": ObjectId(id)})
        return {"data": id, "success": True}

    raise HTTPException(status_code=400, detail=f"Failed to delete media from provider: {result.get('result')}")
