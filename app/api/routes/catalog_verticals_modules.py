"""CRUD APIs for managed catalog verticals and modules (100% PostgreSQL-backed)."""

from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.security import SessionContext, get_current_session
from app.db.models import CatalogModuleModel, CatalogVerticalModel
from app.db.session import get_db_session
from app.services.catalog_cache import get_inactive_keys_cached, invalidate_db_catalog_cache

router = APIRouter(prefix="/api/platform/catalog", tags=["platform catalog verticals & modules"])

PLATFORM_ROLES = {"platform_owner", "platform_admin", "super_admin"}
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,119}$")


def _require_platform_admin(session: SessionContext = Depends(get_current_session)) -> SessionContext:
    if session.role not in PLATFORM_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform admin authority required.",
        )
    return session


def _normalize_slug(value: str) -> str:
    slug = (value or "").strip().lower()
    if not SLUG_RE.match(slug):
        raise ValueError("Slug must start with a letter/digit and contain only lowercase letters, digits, '.', '_', or '-'.")
    return slug


def _normalize_features(module_slug: str, raw_features: list[FeatureItemPayload]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_features:
        f_slug = _normalize_slug(item.slug)
        f_key = (item.key or f"{module_slug}.{f_slug}").strip().lower()
        if f_key in seen:
            continue
        seen.add(f_key)
        # Reuse existing is_active boolean as canonical status; accept status="active"|"inactive" as alias.
        if item.status is not None:
            active_flag = item.status == "active"
        elif item.is_active is not None:
            active_flag = bool(item.is_active)
        else:
            active_flag = True
        out.append({
            "title": item.title.strip(),
            "slug": f_slug,
            "key": f_key,
            "is_active": active_flag,
        })
    return out


def _serialize_feature(feature: dict[str, Any]) -> dict[str, Any]:
    active_flag = bool(feature.get("is_active", feature.get("status", "active") != "inactive"))
    return {
        "title": str(feature.get("title") or feature.get("slug") or ""),
        "slug": str(feature.get("slug") or ""),
        "key": str(feature.get("key") or ""),
        "is_active": active_flag,
        "status": "active" if active_flag else "inactive",
    }


def get_inactive_catalog_keys(db: Session) -> dict[str, set[str]]:
    """Return catalog-inactive module slugs and feature keys via Redis/in-memory cache."""
    return get_inactive_keys_cached(db)


def _serialize_vertical(row: CatalogVerticalModel, modules: list[CatalogModuleModel] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row.id,
        "slug": row.slug,
        "title": row.title,
        "tagline": row.tagline or "",
        "industry": row.industry or "",
        "status": row.status,
        "insights": dict(row.insights or {}),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if modules is not None:
        out["modules"] = [_serialize_module(m) for m in modules]
    return out


def _serialize_module(row: CatalogModuleModel) -> dict[str, Any]:
    return {
        "id": row.id,
        "slug": row.slug,
        "title": row.title,
        "status": row.status,
        "type": row.type,
        "tier": row.tier or "essential",
        "vertical": row.vertical,
        "features": [_serialize_feature(f) for f in (row.features or []) if isinstance(f, dict)],
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _resolve_type_and_vertical(
    module_type: Literal["shared", "vertical"] | None,
    vertical_slug: str | None,
    db: Session,
) -> tuple[str, str | None]:
    clean_vertical = vertical_slug.strip().lower() if vertical_slug and vertical_slug.strip() else None
    if clean_vertical is None:
        if module_type == "vertical":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="vertical slug is required when type is 'vertical'.",
            )
        return "shared", None

    v = db.scalar(select(CatalogVerticalModel).where(CatalogVerticalModel.slug == clean_vertical))
    if not v:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Vertical '{clean_vertical}' not found.",
        )
    if module_type == "shared":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="vertical must be null when type is 'shared'.",
        )
    return "vertical", clean_vertical


class FeatureItemPayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    slug: str = Field(..., min_length=1, max_length=100)
    key: str | None = Field(default=None, max_length=200)
    is_active: bool | None = None
    status: Literal["active", "inactive"] | None = None


class VerticalCreatePayload(BaseModel):
    slug: str = Field(..., min_length=1, max_length=100)
    title: str = Field(..., min_length=1, max_length=255)
    tagline: str = ""
    industry: str = ""
    status: Literal["active", "inactive"] = "active"
    insights: dict[str, Any] = Field(default_factory=dict)

    @field_validator("slug")
    @classmethod
    def _val_slug(cls, v: str) -> str:
        return _normalize_slug(v)


class VerticalUpdatePayload(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    tagline: str | None = None
    industry: str | None = None
    status: Literal["active", "inactive"] | None = None
    insights: dict[str, Any] | None = None


class ModuleCreatePayload(BaseModel):
    slug: str = Field(..., min_length=1, max_length=120)
    title: str = Field(..., min_length=1, max_length=255)
    status: Literal["active", "inactive"] = "active"
    type: Literal["shared", "vertical"] | None = None
    tier: Literal["essential", "extra"] = "essential"
    vertical: str | None = None
    features: list[FeatureItemPayload] = Field(default_factory=list)

    @field_validator("slug")
    @classmethod
    def _val_slug(cls, v: str) -> str:
        return _normalize_slug(v)


class ModuleUpdatePayload(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    status: Literal["active", "inactive"] | None = None
    type: Literal["shared", "vertical"] | None = None
    tier: Literal["essential", "extra"] | None = None
    vertical: str | None = None
    features: list[FeatureItemPayload] | None = None


# ── Verticals CRUD ───────────────────────────────────────────────────────────

@router.get("/verticals")
def list_catalog_verticals(
    status_filter: Literal["active", "inactive"] | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, max_length=120),
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    stmt = select(CatalogVerticalModel)
    if status_filter:
        stmt = stmt.where(CatalogVerticalModel.status == status_filter)
    if search and search.strip():
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(CatalogVerticalModel.slug.ilike(like), CatalogVerticalModel.title.ilike(like)))
    rows = db.scalars(stmt.order_by(CatalogVerticalModel.slug)).all()
    return {"success": True, "total": len(rows), "items": [_serialize_vertical(r) for r in rows]}


@router.get("/verticals/{slug}")
def get_catalog_vertical(
    slug: str,
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    key = slug.strip().lower()
    row = db.scalar(select(CatalogVerticalModel).where(CatalogVerticalModel.slug == key))
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Vertical '{key}' not found.")
    modules = db.scalars(
        select(CatalogModuleModel)
        .where(or_(CatalogModuleModel.vertical == key, CatalogModuleModel.vertical.is_(None)))
        .order_by(CatalogModuleModel.type.desc(), CatalogModuleModel.tier, CatalogModuleModel.slug)
    ).all()
    return {"success": True, "data": _serialize_vertical(row, list(modules))}


@router.post("/verticals", status_code=status.HTTP_201_CREATED)
def create_catalog_vertical(
    payload: VerticalCreatePayload,
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    existing = db.scalar(select(CatalogVerticalModel).where(CatalogVerticalModel.slug == payload.slug))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Vertical with slug '{payload.slug}' already exists.",
        )
    row = CatalogVerticalModel(
        slug=payload.slug,
        title=payload.title.strip(),
        tagline=payload.tagline.strip(),
        industry=payload.industry.strip(),
        status=payload.status,
        insights=payload.insights,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    invalidate_db_catalog_cache()
    return {"success": True, "message": f"Vertical '{row.slug}' created.", "data": _serialize_vertical(row)}


@router.put("/verticals/{slug}")
def update_catalog_vertical(
    slug: str,
    payload: VerticalUpdatePayload,
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    key = slug.strip().lower()
    row = db.scalar(select(CatalogVerticalModel).where(CatalogVerticalModel.slug == key))
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Vertical '{key}' not found.")
    if payload.title is not None:
        row.title = payload.title.strip()
    if payload.tagline is not None:
        row.tagline = payload.tagline.strip()
    if payload.industry is not None:
        row.industry = payload.industry.strip()
    if payload.status is not None:
        row.status = payload.status
    if payload.insights is not None:
        row.insights = payload.insights
    db.commit()
    db.refresh(row)
    invalidate_db_catalog_cache()
    return {"success": True, "message": f"Vertical '{row.slug}' updated.", "data": _serialize_vertical(row)}


@router.delete("/verticals/{slug}")
def delete_catalog_vertical(
    slug: str,
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    key = slug.strip().lower()
    row = db.scalar(select(CatalogVerticalModel).where(CatalogVerticalModel.slug == key))
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Vertical '{key}' not found.")
    linked = db.scalars(select(CatalogModuleModel).where(CatalogModuleModel.vertical == key)).all()
    if linked:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot delete vertical '{key}': {len(linked)} module(s) are still linked to it.",
        )
    db.delete(row)
    db.commit()
    invalidate_db_catalog_cache()
    return {"success": True, "message": f"Vertical '{key}' deleted."}


# ── Modules CRUD ─────────────────────────────────────────────────────────────

@router.get("/modules")
def list_catalog_modules(
    module_type: Literal["shared", "vertical"] | None = Query(default=None, alias="type"),
    tier: Literal["essential", "extra"] | None = Query(default=None),
    vertical: str | None = Query(default=None, max_length=100),
    status_filter: Literal["active", "inactive"] | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, max_length=120),
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    stmt = select(CatalogModuleModel)
    if module_type:
        stmt = stmt.where(CatalogModuleModel.type == module_type)
    if tier:
        stmt = stmt.where(CatalogModuleModel.tier == tier)
    if vertical is not None:
        v = vertical.strip().lower()
        if v == "" or v == "null" or v == "shared":
            stmt = stmt.where(CatalogModuleModel.vertical.is_(None))
        else:
            stmt = stmt.where(CatalogModuleModel.vertical == v)
    if status_filter:
        stmt = stmt.where(CatalogModuleModel.status == status_filter)
    if search and search.strip():
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(CatalogModuleModel.slug.ilike(like), CatalogModuleModel.title.ilike(like)))
    rows = db.scalars(stmt.order_by(CatalogModuleModel.type.desc(), CatalogModuleModel.vertical, CatalogModuleModel.slug)).all()
    return {"success": True, "total": len(rows), "items": [_serialize_module(r) for r in rows]}


@router.get("/modules/{slug}")
def get_catalog_module(
    slug: str,
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    key = slug.strip().lower()
    row = db.scalar(select(CatalogModuleModel).where(CatalogModuleModel.slug == key))
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Module '{key}' not found.")
    return {"success": True, "data": _serialize_module(row)}


@router.post("/modules", status_code=status.HTTP_201_CREATED)
def create_catalog_module(
    payload: ModuleCreatePayload,
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    existing = db.scalar(select(CatalogModuleModel).where(CatalogModuleModel.slug == payload.slug))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Module with slug '{payload.slug}' already exists.",
        )
    resolved_type, resolved_vertical = _resolve_type_and_vertical(payload.type, payload.vertical, db)
    row = CatalogModuleModel(
        slug=payload.slug,
        title=payload.title.strip(),
        status=payload.status,
        type=resolved_type,
        tier=payload.tier,
        vertical=resolved_vertical,
        features=_normalize_features(payload.slug, payload.features),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    invalidate_db_catalog_cache()
    return {"success": True, "message": f"Module '{row.slug}' created.", "data": _serialize_module(row)}


@router.put("/modules/{slug}")
def update_catalog_module(
    slug: str,
    payload: ModuleUpdatePayload,
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    key = slug.strip().lower()
    row = db.scalar(select(CatalogModuleModel).where(CatalogModuleModel.slug == key))
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Module '{key}' not found.")
    if payload.title is not None:
        row.title = payload.title.strip()
    if payload.status is not None:
        row.status = payload.status
    if payload.tier is not None:
        row.tier = payload.tier
    if "type" in payload.model_fields_set or "vertical" in payload.model_fields_set:
        next_vertical = payload.vertical if "vertical" in payload.model_fields_set else row.vertical
        next_type = payload.type if "type" in payload.model_fields_set else None
        resolved_type, resolved_vertical = _resolve_type_and_vertical(next_type, next_vertical, db)
        row.type = resolved_type
        row.vertical = resolved_vertical
    if payload.features is not None:
        row.features = _normalize_features(row.slug, payload.features)
    db.commit()
    db.refresh(row)
    invalidate_db_catalog_cache()
    return {"success": True, "message": f"Module '{row.slug}' updated.", "data": _serialize_module(row)}


@router.delete("/modules/{slug}")
def delete_catalog_module(
    slug: str,
    _: SessionContext = Depends(_require_platform_admin),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    key = slug.strip().lower()
    row = db.scalar(select(CatalogModuleModel).where(CatalogModuleModel.slug == key))
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Module '{key}' not found.")
    db.delete(row)
    db.commit()
    invalidate_db_catalog_cache()
    return {"success": True, "message": f"Module '{key}' deleted."}
