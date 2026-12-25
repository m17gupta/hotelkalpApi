from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from bson import ObjectId
from pymongo import ReturnDocument
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.mongo import get_runtime_mongo_database, get_runtime_motor_database
from app.repositories import platform as platform_repository
from app.services.errors import NotFoundError

SYSTEM_THEME_COLLECTION = "system_admin_themes"
SYSTEM_THEME_HISTORY_COLLECTION = "system_admin_theme_assignments"
BLUEPRINT_COLLECTION = "business_blueprints_v2"
BLUEPRINT_DOCUMENT_KEY = "blueprint"
SYSTEM_DATABASE_NAME = "kalpzero_runtime_system"


DEFAULT_ADMIN_THEME_CONFIG: dict[str, Any] = {
    "schemaVersion": 1,
    "presetId": None,
    "presetKey": "kalp-digital-glass",
    "presetSource": "kalptree",
    "shadcnPresetCode": None,
    "presetUrl": None,
    "axes": {
        "style": "custom",
        "baseColor": "slate",
        "theme": "cyan-violet",
        "chartColor": "cyan",
        "iconLibrary": "lucide",
        "font": "inter",
        "fontHeading": "inter",
        "radius": "default",
        "menuAccent": "default",
        "menuColor": "default",
    },
    "colors": {
        "primary": "#00f0ff",
        "secondary": "#8b5cf6",
        "accent": "#06b6d4",
        "background": "#030712",
        "foreground": "#f8fafc",
        "muted": "#94a3b8",
        "border": "#1e293b",
        "card": "#0f172a",
        "ring": "#00f0ff",
        "sidebarBackground": "#020817",
        "sidebarForeground": "#e2e8f0",
        "sidebarBorder": "#1e293b",
        "sidebarAccent": "#0f172a",
    },
    "buttons": {
        "radius": "12",
    },
    "typography": {
        "headingFont": "Inter",
        "bodyFont": "Inter",
        "monoFont": "JetBrains Mono",
    },
    "appearance": {
        "mode": "dark",
        "chrome": "glass",
    },
    "layout": {
        "sidebar": "inset",
        "layout": "default",
        "density": "default",
        "direction": "ltr",
    },
    "overrides": {},
}


def _seed_theme_presets() -> list[dict[str, Any]]:
    return [
        {
            "key": "kalp-digital-glass",
            "name": "Kalp Digital Glass",
            "description": "Current KalpTree dark admin baseline with glow and glass chrome.",
            "industry": "general",
            "mode": "dark",
            "source": "kalptree",
            "status": "active",
            "brandKitTemplate": normalize_admin_theme_config(
                {
                    "presetKey": "kalp-digital-glass",
                    "presetSource": "kalptree",
                    "colors": DEFAULT_ADMIN_THEME_CONFIG["colors"],
                    "buttons": DEFAULT_ADMIN_THEME_CONFIG["buttons"],
                    "typography": DEFAULT_ADMIN_THEME_CONFIG["typography"],
                    "appearance": DEFAULT_ADMIN_THEME_CONFIG["appearance"],
                    "layout": DEFAULT_ADMIN_THEME_CONFIG["layout"],
                }
            ),
        },
        {
            "key": "kalp-light-default",
            "name": "Kalp Light Default",
            "description": "Light-weight admin baseline for bright workspaces.",
            "industry": "general",
            "mode": "light",
            "source": "kalptree",
            "status": "active",
            "brandKitTemplate": normalize_admin_theme_config(
                {
                    "presetKey": "kalp-light-default",
                    "presetSource": "kalptree",
                    "colors": {
                        "primary": "#0ea5e9",
                        "secondary": "#6366f1",
                        "accent": "#16a34a",
                        "background": "#f8fafc",
                        "foreground": "#0f172a",
                        "muted": "#64748b",
                        "border": "#dbe4f0",
                        "card": "#ffffff",
                        "ring": "#0ea5e9",
                        "sidebarBackground": "#ffffff",
                        "sidebarForeground": "#0f172a",
                        "sidebarBorder": "#e2e8f0",
                        "sidebarAccent": "#f1f5f9",
                    },
                    "appearance": {"mode": "light", "chrome": "solid"},
                }
            ),
        },
        {
            "key": "shadcn-slate-dark",
            "name": "ShadCN Slate Dark",
            "description": "Dark preset inspired by shadcn semantics with flatter surfaces.",
            "industry": "general",
            "mode": "dark",
            "source": "shadcn-inspired",
            "status": "active",
            "brandKitTemplate": normalize_admin_theme_config(
                {
                    "presetKey": "shadcn-slate-dark",
                    "presetSource": "shadcn-inspired",
                    "axes": {"style": "default", "baseColor": "slate"},
                    "colors": {
                        "primary": "#38bdf8",
                        "secondary": "#6366f1",
                        "accent": "#22c55e",
                        "background": "#0b1120",
                        "foreground": "#e2e8f0",
                        "muted": "#94a3b8",
                        "border": "#1f2937",
                        "card": "#0f172a",
                        "ring": "#38bdf8",
                        "sidebarBackground": "#020617",
                        "sidebarForeground": "#e2e8f0",
                        "sidebarBorder": "#1f2937",
                        "sidebarAccent": "#111827",
                    },
                    "buttons": {"radius": "8"},
                    "appearance": {"mode": "dark", "chrome": "flat"},
                }
            ),
        },
        {
            "key": "shadcn-slate-light",
            "name": "ShadCN Slate Light",
            "description": "Light preset inspired by shadcn semantic surfaces.",
            "industry": "general",
            "mode": "light",
            "source": "shadcn-inspired",
            "status": "active",
            "brandKitTemplate": normalize_admin_theme_config(
                {
                    "presetKey": "shadcn-slate-light",
                    "presetSource": "shadcn-inspired",
                    "axes": {"style": "default", "baseColor": "slate"},
                    "colors": {
                        "primary": "#0ea5e9",
                        "secondary": "#6366f1",
                        "accent": "#16a34a",
                        "background": "#f8fafc",
                        "foreground": "#0f172a",
                        "muted": "#64748b",
                        "border": "#e2e8f0",
                        "card": "#ffffff",
                        "ring": "#0ea5e9",
                        "sidebarBackground": "#ffffff",
                        "sidebarForeground": "#0f172a",
                        "sidebarBorder": "#e2e8f0",
                        "sidebarAccent": "#f8fafc",
                    },
                    "buttons": {"radius": "8"},
                    "appearance": {"mode": "light", "chrome": "solid"},
                }
            ),
        },
        {
            "key": "maia-taupe-figtree",
            "name": "Maia Taupe Figtree",
            "description": "Starter preset decoded from shadcn preset b7VDeYeLw.",
            "industry": "general",
            "mode": "dark",
            "source": "shadcn",
            "status": "active",
            "shadcnPresetCode": "b7VDeYeLw",
            "presetUrl": "https://ui.shadcn.com/create?preset=b7VDeYeLw",
            "brandKitTemplate": normalize_admin_theme_config(
                {
                    "presetKey": "maia-taupe-figtree",
                    "presetSource": "shadcn",
                    "shadcnPresetCode": "b7VDeYeLw",
                    "presetUrl": "https://ui.shadcn.com/create?preset=b7VDeYeLw",
                    "axes": {
                        "style": "maia",
                        "baseColor": "taupe",
                        "theme": "taupe",
                        "chartColor": "taupe",
                        "iconLibrary": "hugeicons",
                        "font": "figtree",
                        "fontHeading": "inherit",
                        "radius": "default",
                        "menuAccent": "subtle",
                        "menuColor": "default",
                    },
                    "colors": {
                        "primary": "#b83280",
                        "secondary": "#6b7280",
                        "accent": "#2f855a",
                        "background": "#14110f",
                        "foreground": "#f7f3ef",
                        "muted": "#a8a29e",
                        "border": "#3f3f46",
                        "card": "#211d1a",
                        "ring": "#b83280",
                        "sidebarBackground": "#181412",
                        "sidebarForeground": "#f7f3ef",
                        "sidebarBorder": "#3f3f46",
                        "sidebarAccent": "#211d1a",
                    },
                    "typography": {
                        "headingFont": "Figtree",
                        "bodyFont": "Figtree",
                        "monoFont": "JetBrains Mono",
                    },
                    "appearance": {"mode": "dark", "chrome": "flat"},
                }
            ),
        },
        {
            "key": "ops-compact-dark",
            "name": "Ops Compact Dark",
            "description": "Compact operator-focused dark preset with minimal glow.",
            "industry": "operations",
            "mode": "dark",
            "source": "kalptree",
            "status": "active",
            "brandKitTemplate": normalize_admin_theme_config(
                {
                    "presetKey": "ops-compact-dark",
                    "presetSource": "kalptree",
                    "colors": {
                        "primary": "#22d3ee",
                        "secondary": "#38bdf8",
                        "accent": "#22c55e",
                        "background": "#0b1220",
                        "foreground": "#e2e8f0",
                        "muted": "#94a3b8",
                        "border": "#334155",
                        "card": "#111827",
                        "ring": "#22d3ee",
                        "sidebarBackground": "#0b1220",
                        "sidebarForeground": "#e2e8f0",
                        "sidebarBorder": "#334155",
                        "sidebarAccent": "#111827",
                    },
                    "buttons": {"radius": "6"},
                    "typography": {
                        "headingFont": "DM Sans",
                        "bodyFont": "DM Sans",
                        "monoFont": "JetBrains Mono",
                    },
                    "appearance": {"mode": "dark", "chrome": "flat"},
                    "layout": {"density": "compact"},
                }
            ),
        },
    ]


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(base)
    for key, value in patch.items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def normalize_admin_theme_config(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        payload = {}
    merged = _deep_merge(DEFAULT_ADMIN_THEME_CONFIG, payload)
    return merged


def config_to_runtime_payload(config: dict[str, Any]) -> dict[str, Any]:
    theme = normalize_admin_theme_config(config)
    return {
        "schemaVersion": theme["schemaVersion"],
        "presetId": theme.get("presetId"),
        "presetKey": theme.get("presetKey"),
        "presetSource": theme.get("presetSource"),
        "shadcnPresetCode": theme.get("shadcnPresetCode"),
        "presetUrl": theme.get("presetUrl"),
        "axes": theme.get("axes", {}),
        "colors": theme["colors"],
        "buttons": theme["buttons"],
        "typography": theme["typography"],
        "appearance": theme["appearance"],
        "layout": theme["layout"],
        "overrides": theme.get("overrides", {}),
        "updatedAt": theme.get("updatedAt"),
        "updatedBy": theme.get("updatedBy"),
    }


def config_to_legacy_theme_tokens(config: dict[str, Any]) -> dict[str, Any]:
    theme = normalize_admin_theme_config(config)
    colors = theme["colors"]
    typography = theme["typography"]
    layout = theme["layout"]
    appearance = theme["appearance"]
    return {
        "brand_name": "KalpTree Admin",
        "primary_color": colors["primary"],
        "accent_color": colors["accent"],
        "surface_color": colors["card"],
        "ink_color": colors["foreground"],
        "muted_color": colors["muted"],
        "heading_font": typography["headingFont"],
        "body_font": typography["bodyFont"],
        "radius_scale": _radius_scale_from_value(theme["buttons"].get("radius")),
        "density": _legacy_density(layout.get("density")),
        "motion_profile": _motion_profile_from_chrome(appearance.get("chrome")),
        "mode": appearance.get("mode"),
        "chrome": appearance.get("chrome"),
        "direction": layout.get("direction"),
    }


def legacy_theme_to_config(legacy_theme: Any) -> dict[str, Any]:
    if not isinstance(legacy_theme, dict):
        return deepcopy(DEFAULT_ADMIN_THEME_CONFIG)

    colors = legacy_theme.get("colors") if isinstance(legacy_theme.get("colors"), dict) else {}
    typography = legacy_theme.get("typography") if isinstance(legacy_theme.get("typography"), dict) else {}
    patch: dict[str, Any] = {
        "colors": {
            "primary": legacy_theme.get("primary_color") or colors.get("primary"),
            "secondary": colors.get("secondary"),
            "accent": legacy_theme.get("accent_color") or colors.get("accent"),
            "background": colors.get("background") or colors.get("surface"),
            "foreground": legacy_theme.get("ink_color") or colors.get("text"),
            "muted": legacy_theme.get("muted_color"),
            "border": colors.get("border"),
            "card": legacy_theme.get("surface_color") or colors.get("surface") or colors.get("background"),
            "ring": colors.get("ring") or legacy_theme.get("accent_color") or colors.get("primary"),
        },
        "typography": {
            "headingFont": legacy_theme.get("heading_font") or typography.get("headingFont"),
            "bodyFont": legacy_theme.get("body_font") or typography.get("bodyFont"),
        },
        "buttons": {
            "radius": _radius_value_from_scale(legacy_theme.get("radius_scale")),
        },
        "layout": {
            "density": _layout_density_from_legacy(legacy_theme.get("density")),
            "direction": legacy_theme.get("direction") or "ltr",
        },
        "appearance": {
            "mode": legacy_theme.get("mode") or "dark",
            "chrome": legacy_theme.get("chrome") or _chrome_from_motion_profile(legacy_theme.get("motion_profile")),
        },
    }
    return normalize_admin_theme_config(patch)


def _radius_scale_from_value(value: Any) -> str:
    try:
        radius = float(str(value))
    except (TypeError, ValueError):
        radius = 12
    if radius <= 4:
        return "sharp"
    if radius <= 10:
        return "soft"
    return "rounded"


def _radius_value_from_scale(value: Any) -> str:
    if value == "sharp":
        return "4"
    if value == "soft":
        return "8"
    return "12"


def _legacy_density(value: Any) -> str:
    if value == "compact":
        return "compact"
    return "comfortable"


def _layout_density_from_legacy(value: Any) -> str:
    if value == "compact":
        return "compact"
    return "default"


def _motion_profile_from_chrome(value: Any) -> str:
    if value == "glass":
        return "lively"
    if value == "solid":
        return "minimal"
    return "calm"


def _chrome_from_motion_profile(value: Any) -> str:
    if value == "lively":
        return "glass"
    if value == "minimal":
        return "solid"
    return "flat"


def _system_db():
    return get_runtime_mongo_database(get_settings(), database_name=SYSTEM_DATABASE_NAME)


def _system_motor_db():
    return get_runtime_motor_database(get_settings(), database_name=SYSTEM_DATABASE_NAME)


def _serialize_mongo(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    serialized = dict(doc)
    if "_id" in serialized:
        serialized["_id"] = str(serialized["_id"])
    return serialized


def ensure_system_theme_seeded() -> None:
    collection = _system_db()[SYSTEM_THEME_COLLECTION]
    if collection.count_documents({}) > 0:
        return

    now = datetime.now(tz=UTC).isoformat()
    docs = []
    for item in _seed_theme_presets():
        doc = {
            **item,
            "createdAt": now,
            "updatedAt": now,
        }
        docs.append(doc)
    if docs:
        collection.insert_many(docs)


def list_system_themes() -> list[dict[str, Any]]:
    ensure_system_theme_seeded()
    docs = list(_system_db()[SYSTEM_THEME_COLLECTION].find({}).sort("updatedAt", -1))
    return [_serialize_mongo(doc) for doc in docs if doc]


def create_system_theme(payload: dict[str, Any], *, actor_email: str | None) -> dict[str, Any]:
    ensure_system_theme_seeded()
    theme = _normalize_system_theme_document(payload, actor_email=actor_email)
    result = _system_db()[SYSTEM_THEME_COLLECTION].insert_one(theme)
    doc = _system_db()[SYSTEM_THEME_COLLECTION].find_one({"_id": result.inserted_id})
    serialized = _serialize_mongo(doc)
    if serialized is None:
        raise RuntimeError("Inserted theme could not be retrieved.")
    return serialized


def update_system_theme(payload: dict[str, Any], *, actor_email: str | None) -> dict[str, Any]:
    ensure_system_theme_seeded()
    raw_id = str(payload.get("_id") or "").strip()
    if not raw_id:
        raise NotFoundError("Theme id is required.")
    update_payload = _normalize_system_theme_document(payload, actor_email=actor_email, preserve_create=True)
    update_payload.pop("_id", None)
    result = _system_db()[SYSTEM_THEME_COLLECTION].find_one_and_update(
        {"_id": ObjectId(raw_id)},
        {"$set": update_payload},
        return_document=ReturnDocument.AFTER,
    )
    serialized = _serialize_mongo(result)
    if serialized is None:
        raise NotFoundError(f"Theme '{raw_id}' not found.")
    return serialized


def delete_system_theme(theme_id: str) -> None:
    ensure_system_theme_seeded()
    _system_db()[SYSTEM_THEME_COLLECTION].delete_one({"_id": ObjectId(theme_id)})


def _normalize_system_theme_document(
    payload: dict[str, Any],
    *,
    actor_email: str | None,
    preserve_create: bool = False,
) -> dict[str, Any]:
    now = datetime.now(tz=UTC).isoformat()
    config = normalize_admin_theme_config(
        payload.get("brandKitTemplate") if isinstance(payload.get("brandKitTemplate"), dict) else payload
    )
    if payload.get("key"):
        config["presetKey"] = str(payload["key"]).strip()
    if payload.get("shadcnPresetCode"):
        config["shadcnPresetCode"] = str(payload["shadcnPresetCode"]).strip()
    if payload.get("presetUrl"):
        config["presetUrl"] = str(payload["presetUrl"]).strip()
    config["updatedAt"] = now
    config["updatedBy"] = actor_email

    doc = {
        "_id": payload.get("_id"),
        "key": str(payload.get("key") or config.get("presetKey") or "").strip(),
        "name": str(payload.get("name") or payload.get("label") or "Admin Theme").strip(),
        "description": str(payload.get("description") or "").strip(),
        "industry": str(payload.get("industry") or payload.get("businessType") or "general").strip(),
        "mode": config["appearance"]["mode"],
        "source": str(payload.get("source") or config.get("presetSource") or "custom").strip(),
        "status": str(payload.get("status") or "active").strip(),
        "shadcnPresetCode": config.get("shadcnPresetCode"),
        "presetUrl": config.get("presetUrl"),
        "brandKitTemplate": config,
        "updatedAt": now,
        "updatedBy": actor_email,
    }
    if not preserve_create or not payload.get("createdAt"):
        doc["createdAt"] = str(payload.get("createdAt") or now)
    if not doc.get("_id"):
        doc.pop("_id", None)
    return doc


async def get_admin_theme_for_tenant(*, tenant_slug: str, database_name: str | None) -> dict[str, Any]:
    db = get_runtime_motor_database(get_settings(), database_name=database_name)
    blueprint = await db[BLUEPRINT_COLLECTION].find_one(
        {"tenant.slug": tenant_slug}
    ) or await db[BLUEPRINT_COLLECTION].find_one({})
    if blueprint is None:
        raise NotFoundError(f"Blueprint not found for tenant '{tenant_slug}'.")

    admin_exp = (blueprint.get("experience") or {}).get("admin") if isinstance(blueprint.get("experience"), dict) else {}
    config = blueprint.get("admin_theme_config") if isinstance(blueprint.get("admin_theme_config"), dict) else None
    if config is None:
        config = legacy_theme_to_config(blueprint.get("admin_theme") or (admin_exp or {}).get("theme"))
    return config_to_runtime_payload(config)


async def update_admin_theme_for_tenant(
    *,
    tenant_slug: str,
    database_name: str | None,
    theme_payload: dict[str, Any],
    actor_email: str | None,
) -> dict[str, Any]:
    db = get_runtime_motor_database(get_settings(), database_name=database_name)
    normalized = normalize_admin_theme_config(theme_payload)
    normalized["updatedAt"] = datetime.now(tz=UTC).isoformat()
    normalized["updatedBy"] = actor_email
    runtime_payload = config_to_runtime_payload(normalized)
    legacy_snapshot = config_to_legacy_theme_tokens(normalized)

    update_fields: dict[str, Any] = {
        "admin_theme_config": normalized,
        "admin_theme": legacy_snapshot,
        "experience.admin.theme": legacy_snapshot,
        "audit.updatedAt": datetime.now(tz=UTC).isoformat(),
    }

    existing = await db[BLUEPRINT_COLLECTION].find_one(
        {"tenant.slug": tenant_slug},
    ) or await db[BLUEPRINT_COLLECTION].find_one({})
    if existing is None:
        raise NotFoundError(f"Blueprint not found for tenant '{tenant_slug}'.")

    result = await db[BLUEPRINT_COLLECTION].find_one_and_update(
        {"_id": existing["_id"]},
        {"$set": update_fields},
        return_document=ReturnDocument.AFTER,
    )
    if result is None:
        raise NotFoundError(f"Blueprint not found for tenant '{tenant_slug}'.")
    return runtime_payload


def apply_theme_to_tenant(
    *,
    tenant_slug: str,
    database_name: str,
    theme_config: dict[str, Any],
    actor_email: str | None,
) -> None:
    db = get_runtime_mongo_database(get_settings(), database_name=database_name)
    normalized = normalize_admin_theme_config(theme_config)
    normalized["updatedAt"] = datetime.now(tz=UTC).isoformat()
    normalized["updatedBy"] = actor_email
    legacy_snapshot = config_to_legacy_theme_tokens(normalized)
    blueprint = db[BLUEPRINT_COLLECTION].find_one({"tenant.slug": tenant_slug})
    if blueprint is None:
        blueprint = db[BLUEPRINT_COLLECTION].find_one({})
    if blueprint is None:
        raise NotFoundError(f"Blueprint not found for tenant '{tenant_slug}'.")

    db[BLUEPRINT_COLLECTION].update_one(
        {"_id": blueprint["_id"]},
        {
            "$set": {
                "admin_theme_config": normalized,
                "admin_theme": legacy_snapshot,
                "experience.admin.theme": legacy_snapshot,
                "audit.updatedAt": datetime.now(tz=UTC).isoformat(),
            }
        },
    )


def resolve_theme_by_identity(*, theme_id: str | None, theme_key: str | None) -> dict[str, Any]:
    ensure_system_theme_seeded()
    collection = _system_db()[SYSTEM_THEME_COLLECTION]
    doc = None
    if theme_id:
        doc = collection.find_one({"_id": ObjectId(theme_id)})
    if doc is None and theme_key:
        doc = collection.find_one({"key": theme_key})
    serialized = _serialize_mongo(doc)
    if serialized is None:
        raise NotFoundError("Theme preset not found.")
    return serialized


def list_theme_apply_history(*, limit: int) -> list[dict[str, Any]]:
    docs = list(_system_db()[SYSTEM_THEME_HISTORY_COLLECTION].find({}).sort("createdAt", -1).limit(limit))
    return [_serialize_mongo(doc) for doc in docs if doc]


def resolve_apply_targets(
    db: Session,
    *,
    mode: str,
    session_tenant_slug: str | None,
    selected_tenant_key: str | None,
    raw_filter: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if mode == "active_tenant":
        if not session_tenant_slug or session_tenant_slug == "platform_control":
            raise NotFoundError("An active tenant is required for active_tenant mode.")
        tenant = (
            platform_repository.get_tenant_by_slug(db, session_tenant_slug)
            or platform_repository.get_tenant_by_id(db, session_tenant_slug)
        )
        if tenant is None:
            raise NotFoundError(f"Tenant '{session_tenant_slug}' not found.")
        return [_tenant_to_apply_target(tenant)]

    if mode == "selected_tenant":
        if not selected_tenant_key:
            raise NotFoundError("tenantKey is required for selected_tenant mode.")
        tenant = platform_repository.get_tenant_by_slug(db, selected_tenant_key)
        if tenant is None:
            raise NotFoundError(f"Tenant '{selected_tenant_key}' not found.")
        return [_tenant_to_apply_target(tenant)]

    filters = raw_filter or {}
    business_type = str(filters.get("businessType") or "").strip().lower()
    industry = str(filters.get("industry") or "").strip().lower()
    agency_id = str(filters.get("agencyId") or "").strip()
    try:
        limit = max(1, min(int(filters.get("limit") or 50), 200))
    except (TypeError, ValueError):
        limit = 50

    matches = []
    for tenant in platform_repository.list_tenants(db):
        if tenant.slug == "platform-control":
            continue
        if business_type and (tenant.business_type or "").strip().lower() != business_type:
            continue
        if industry and (tenant.business_type or tenant.vertical_packs or "").strip().lower() != industry:
            continue
        if agency_id and str(tenant.agency_id) != agency_id:
            continue
        matches.append(_tenant_to_apply_target(tenant))
        if len(matches) >= limit:
            break
    return matches


def _tenant_to_apply_target(tenant: Any) -> dict[str, Any]:
    return {
        "tenantKey": tenant.slug,
        "tenantName": tenant.display_name,
        "businessType": tenant.business_type or tenant.vertical_packs,
        "industry": tenant.business_type or tenant.vertical_packs,
        "agencyId": str(tenant.agency_id),
        "databaseName": tenant.mongo_db_name,
        "tenantId": str(tenant.id),
    }


def record_theme_assignment_history(
    *,
    theme: dict[str, Any],
    mode: str,
    requested_by_email: str | None,
    requested_by_role: str,
    target_count: int,
    applied_count: int,
    scope_agency_id: str | None,
) -> None:
    _system_db()[SYSTEM_THEME_HISTORY_COLLECTION].insert_one(
        {
            "themeName": theme.get("name"),
            "themeKey": theme.get("key"),
            "mode": mode,
            "targetCount": target_count,
            "appliedCount": applied_count,
            "scopeAgencyId": scope_agency_id,
            "requestedBy": {
                "email": requested_by_email,
                "role": requested_by_role,
            },
            "createdAt": datetime.now(tz=UTC).isoformat(),
        }
    )
