"""Cached PostgreSQL catalog loader (Redis first, automatic in-memory TTL fallback)."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.redis import get_redis_client
from app.db.models import CatalogModuleModel, CatalogVerticalModel

CACHE_KEY = "kalp:catalog:verticals_modules:v1"
CACHE_TTL_SECONDS = 300

_lock = threading.Lock()
_mem_payload: dict[str, Any] | None = None
_mem_expires_at: float = 0.0


def _try_redis_get() -> dict[str, Any] | None:
    try:
        client = get_redis_client()
        if client is None:
            return None
        raw = client.get(CACHE_KEY)
        if not raw:
            return None
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and "verticals" in parsed and "shared" in parsed:
            return parsed
    except Exception:
        return None
    return None


def _try_redis_set(payload: dict[str, Any]) -> bool:
    try:
        client = get_redis_client()
        if client is None:
            return False
        client.setex(CACHE_KEY, CACHE_TTL_SECONDS, json.dumps(payload))
        return True
    except Exception:
        return False


def _try_redis_delete() -> None:
    try:
        client = get_redis_client()
        if client is not None:
            client.delete(CACHE_KEY)
    except Exception:
        return


def _build_from_db(db: Session) -> dict[str, Any]:
    v_rows = db.scalars(select(CatalogVerticalModel).order_by(CatalogVerticalModel.slug)).all()
    m_rows = db.scalars(select(CatalogModuleModel).order_by(CatalogModuleModel.slug)).all()

    verticals: dict[str, dict[str, Any]] = {}
    for v in v_rows:
        verticals[v.slug] = {
            "label": v.title,
            "tagline": v.tagline or "",
            "industry": v.industry or "",
            "status": v.status or "active",
            "essentials": {"modules": [], "features": []},
            "modules": {},
        }

    shared: dict[str, list[str]] = {}
    module_definitions: dict[str, dict[str, Any]] = {}
    feature_definitions: dict[str, dict[str, Any]] = {}
    inactive_modules: list[str] = []
    inactive_features: list[str] = []

    for m in m_rows:
        is_mod_active = (m.status or "active") == "active"
        if not is_mod_active:
            inactive_modules.append(m.slug)

        feat_keys: list[str] = []
        for f in (m.features or []):
            if not isinstance(f, dict):
                continue
            f_slug = str(f.get("slug") or "").strip().lower()
            f_key = str(f.get("key") or f"{m.slug}.{f_slug}").strip().lower()
            if not f_key:
                continue
            f_active = bool(f.get("is_active", f.get("status", "active") != "inactive"))
            feat_keys.append(f_key)
            feature_definitions[f_key] = {
                "label": ("Restaurant · " + f_key.rsplit(".", 1)[-1].replace("_", " ").title()
                          if m.slug == "hotel.kitchen" else str(f.get("title") or f_slug.replace("_", " ").title())),
                "slug": f_slug,
                "key": f_key,
                "module": m.slug,
                "owner": m.vertical or "shared",
                "is_active": f_active,
                "status": "active" if f_active else "inactive",
                "effective_active": is_mod_active and f_active,
                "controlKind": "capability",
            }
            if not is_mod_active or not f_active:
                inactive_features.append(f_key)

        is_shared = m.vertical is None or m.type == "shared"
        if is_shared:
            shared[m.slug] = feat_keys
            module_definitions[m.slug] = {
                "label": "Restaurant (legacy Hotel access)" if m.slug == "hotel.kitchen" else m.title,
                "group": "Shared",
                "owner": "shared",
                "status": m.status or "active",
                "tier": m.tier or "extra",
                "applicability": ["*"],
                "controlKind": "shared-module",
            }
        else:
            v_slug = m.vertical.strip().lower()
            if v_slug not in verticals:
                verticals[v_slug] = {
                    "label": v_slug.replace("_", " ").title(),
                    "tagline": "",
                    "industry": "",
                    "status": "active",
                    "essentials": {"modules": [], "features": []},
                    "modules": {},
                }
            verticals[v_slug]["modules"][m.slug] = feat_keys
            if (m.tier or "essential") == "essential":
                verticals[v_slug]["essentials"]["modules"].append(m.slug)
                verticals[v_slug]["essentials"]["features"].extend(feat_keys)
            module_definitions[m.slug] = {
                "label": "Restaurant (legacy Hotel access)" if m.slug == "hotel.kitchen" else m.title,
                "group": verticals[v_slug]["label"],
                "owner": v_slug,
                "status": m.status or "active",
                "tier": m.tier or "essential",
                "applicability": [v_slug],
                "controlKind": "vertical-module" if (m.tier or "essential") == "essential" else "optional-add-on",
            }

    return {
        "verticals": verticals,
        "shared": shared,
        "moduleDefinitions": module_definitions,
        "featureDefinitions": feature_definitions,
        "inactiveModules": sorted(set(inactive_modules)),
        "inactiveFeatures": sorted(set(inactive_features)),
    }


def load_db_catalog(db: Session) -> dict[str, Any]:
    """Return catalog snapshot from Redis if available, else in-memory TTL cache, else PostgreSQL."""
    global _mem_payload, _mem_expires_at
    redis_hit = _try_redis_get()
    if redis_hit is not None:
        return {**redis_hit, "cacheSource": "redis"}

    now = time.monotonic()
    with _lock:
        if _mem_payload is not None and now < _mem_expires_at:
            return {**_mem_payload, "cacheSource": "memory"}

    fresh = _build_from_db(db)
    wrote_redis = _try_redis_set(fresh)
    with _lock:
        _mem_payload = fresh
        _mem_expires_at = time.monotonic() + CACHE_TTL_SECONDS
    return {**fresh, "cacheSource": "database_cached_redis" if wrote_redis else "database_cached_memory"}


def get_inactive_keys_cached(db: Session) -> dict[str, set[str]]:
    """Fast cached lookup of inactive catalog module slugs and feature keys."""
    snap = load_db_catalog(db)
    return {
        "modules": set(snap.get("inactiveModules") or []),
        "features": set(snap.get("inactiveFeatures") or []),
    }


def invalidate_db_catalog_cache() -> None:
    """Clear both Redis and in-memory catalog caches after any CRUD mutation."""
    global _mem_payload, _mem_expires_at
    with _lock:
        _mem_payload = None
        _mem_expires_at = 0.0
    _try_redis_delete()
