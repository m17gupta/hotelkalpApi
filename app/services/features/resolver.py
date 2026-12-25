"""Standard Feature Resolver & Legacy Compatibility Adapter - Python Backend

Provides:
- Stored vs. Effective state computation.
- Strict DAG dependency checking.
- Core feature protection.
- Legacy fallback mapping without data mutation.
- FastAPI dependency guard `require_feature(feature_key)`.
- Per-tenant in-memory cache with immediate invalidation.
"""
from __future__ import annotations

import time
from typing import Any, Callable
from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.services.features.registry import (
    ALL_FEATURE_KEYS,
    FEATURE_REGISTRY,
    FeatureDefinition,
)

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SECONDS = 60.0


def invalidate_feature_cache(tenant_id_or_slug: str | None = None) -> None:
    if not tenant_id_or_slug:
        _CACHE.clear()
        return
    _CACHE.pop(str(tenant_id_or_slug), None)


def _read_stored_toggle(feature: FeatureDefinition, blueprint: dict[str, Any]) -> bool:
    if feature.core:
        return True

    # 1. New standard storage: blueprint.features.stored[key]
    features_obj = blueprint.get("features") or (blueprint.get("payload") if isinstance(blueprint.get("payload"), dict) else {}).get("features")
    if isinstance(features_obj, dict):
        stored = features_obj.get("stored")
        if isinstance(stored, dict) and feature.key in stored:
            val = stored[feature.key]
            if isinstance(val, bool):
                return val

    # 2. Platform features map: blueprint.platform.features[key]
    platform = blueprint.get("platform")
    if isinstance(platform, dict):
        plat_features = platform.get("features")
        if isinstance(plat_features, dict) and feature.key in plat_features:
            val = plat_features[feature.key]
            if isinstance(val, bool):
                return val

    # 3. Enabled features array: blueprint.enabled_features[]
    enabled_features = blueprint.get("enabled_features")
    if isinstance(enabled_features, list) and feature.key in enabled_features:
        return True

    # 4. Legacy aliases check
    for legacy_key in feature.legacy_keys:
        if isinstance(platform, dict):
            plat_features = platform.get("features")
            if isinstance(plat_features, dict) and legacy_key in plat_features:
                val = plat_features[legacy_key]
                if isinstance(val, bool):
                    return val

        if isinstance(enabled_features, list) and legacy_key in enabled_features:
            return True

        if legacy_key.startswith("enabled_modules."):
            mod_name = legacy_key.replace("enabled_modules.", "")
            enabled_mods = blueprint.get("enabled_modules")
            if isinstance(enabled_mods, dict) and mod_name in enabled_mods:
                val = enabled_mods[mod_name]
                if isinstance(val, bool):
                    return val

        if legacy_key in {"cod", "cod_payment"}:
            gateways = (
                (blueprint.get("commerce") or {})
                .get("paymentProviders", {})
                .get("gateways", [])
            )
            if isinstance(gateways, list):
                for gw in gateways:
                    if isinstance(gw, dict) and gw.get("id") == "cod":
                        if "enabled" in gw and isinstance(gw["enabled"], bool):
                            return gw["enabled"]

    # 5. Default fallback (Zero regression)
    return feature.default_enabled


def resolve_effective_features(
    blueprint_dict: dict[str, Any] | None,
    *,
    tenant_id: str | None = None,
    plan_entitlements: dict[str, bool] | None = None,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    cache_key = str(tenant_id or (blueprint_dict or {}).get("id") or (blueprint_dict or {}).get("tenant_slug") or "")
    now = time.time()

    if not bypass_cache and cache_key:
        if cache_key in _CACHE:
            ts, cached_result = _CACHE[cache_key]
            if now - ts < _CACHE_TTL_SECONDS:
                return cached_result

    raw = blueprint_dict or {}
    inner = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
    payload = {**raw, **inner}
    if "features" in raw:
        payload["features"] = raw["features"]
    elif "features" in inner:
        payload["features"] = inner["features"]
    plan = plan_entitlements or {}

    stored_map: dict[str, bool] = {}
    for key in ALL_FEATURE_KEYS:
        def_ = FEATURE_REGISTRY[key]
        stored_map[key] = _read_stored_toggle(def_, payload)

    effective_map: dict[str, bool] = {}
    statuses: dict[str, dict[str, Any]] = {}

    canonical = (payload.get("platform") or {}).get("features") or {}
    canonical = canonical if isinstance(canonical, dict) else {}
    checkout = ((((payload.get("verticals") or {}).get("commerce") or {}).get("configuration") or {}).get("checkout") or {})
    selling_disabled = checkout.get("enabled") is False or canonical.get("commerce.checkout") is False
    for key in ALL_FEATURE_KEYS:
        def_ = FEATURE_REGISTRY[key]
        aliases = [alias for alias in def_.legacy_keys if alias.startswith("commerce.")]
        explicit = [canonical[alias] for alias in aliases if isinstance(canonical.get(alias), bool)]
        blocked_selling = selling_disabled and any(alias in {"commerce.cart", "commerce.checkout"} for alias in aliases)
        if blocked_selling or (explicit and not any(explicit)):
            effective_map[key] = False
            statuses[key] = {"key": key, "label": def_.label, "category": def_.category,
                             "core": def_.core, "stored": stored_map[key], "effective": False,
                             "reason": "business_capability_disabled", "requires": def_.requires,
                             "enhances": def_.enhances}
        elif def_.core:
            effective_map[key] = True
            statuses[key] = {
                "key": key,
                "label": def_.label,
                "category": def_.category,
                "core": True,
                "stored": True,
                "effective": True,
                "reason": "core_feature",
                "requires": def_.requires,
                "enhances": def_.enhances,
            }
        elif not stored_map.get(key, False):
            effective_map[key] = False
            statuses[key] = {
                "key": key,
                "label": def_.label,
                "category": def_.category,
                "core": False,
                "stored": False,
                "effective": False,
                "reason": "disabled_by_tenant",
                "requires": def_.requires,
                "enhances": def_.enhances,
            }
        elif plan.get(key) is False:
            effective_map[key] = False
            statuses[key] = {
                "key": key,
                "label": def_.label,
                "category": def_.category,
                "core": False,
                "stored": True,
                "effective": False,
                "reason": "not_in_plan",
                "requires": def_.requires,
                "enhances": def_.enhances,
            }
        else:
            effective_map[key] = True
            statuses[key] = {
                "key": key,
                "label": def_.label,
                "category": def_.category,
                "core": False,
                "stored": True,
                "effective": True,
                "reason": "enabled",
                "requires": def_.requires,
                "enhances": def_.enhances,
            }

    # Strict DAG multi-pass resolution
    changed = True
    passes = 0
    max_passes = len(ALL_FEATURE_KEYS) + 2

    while changed and passes < max_passes:
        changed = False
        passes += 1

        for key in ALL_FEATURE_KEYS:
            def_ = FEATURE_REGISTRY[key]
            if not effective_map.get(key):
                continue

            for parent_key in def_.requires:
                if not effective_map.get(parent_key, False):
                    effective_map[key] = False
                    statuses[key]["effective"] = False
                    statuses[key]["reason"] = "disabled_by_dependency"
                    statuses[key]["blockedByParent"] = parent_key
                    statuses[key]["blockedReason"] = f"Requires '{FEATURE_REGISTRY[parent_key].label}' to be enabled."
                    changed = True
                    break

    result = {
        "tenantId": tenant_id,
        "effectiveMap": effective_map,
        "storedMap": stored_map,
        "statuses": statuses,
        "enabledKeys": [k for k, v in effective_map.items() if v],
        "disabledKeys": [k for k, v in effective_map.items() if not v],
    }

    if cache_key:
        _CACHE[cache_key] = (now, result)

    return result


def is_feature_enabled(
    feature_key: str,
    blueprint_dict: dict[str, Any] | None,
    *,
    tenant_id: str | None = None,
) -> bool:
    resolved = resolve_effective_features(blueprint_dict, tenant_id=tenant_id)
    return bool(resolved.get("effectiveMap", {}).get(feature_key, False))


def require_feature(feature_key: str) -> Callable:
    """FastAPI route dependency that verifies the requested feature is effectively active.
    Returns HTTP 403 with standard FEATURE_DISABLED envelope if inactive.
    """
    def _dependency(
        session: SessionContext = Depends(get_current_session),
    ):
        from app.core.config import get_settings
        from app.db.mongo import get_runtime_mongo_database
        from app.services.platform import select_business_blueprint_record

        db_name = session.tenant_db_name or "default"
        runtime_db = get_runtime_mongo_database(get_settings(), database_name=db_name)
        blueprint_doc = select_business_blueprint_record(runtime_db, session.tenant_id, tenant_slug=session.tenant_slug) or {}

        resolved = resolve_effective_features(blueprint_doc, tenant_id=session.tenant_id)
        if not resolved.get("effectiveMap", {}).get(feature_key, False):
            status_info = resolved.get("statuses", {}).get(feature_key, {})
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "FEATURE_DISABLED",
                    "feature": feature_key,
                    "reason": status_info.get("reason", "disabled"),
                    "blockedBy": status_info.get("blockedByParent"),
                    "message": status_info.get("blockedReason") or f"Feature '{feature_key}' is currently disabled for this business.",
                },
            )
        return True

    return _dependency
