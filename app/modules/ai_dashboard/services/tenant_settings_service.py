from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection, AsyncIOMotorDatabase

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager
from app.modules.ai_dashboard.utils.bson import BsonConverter


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if not isinstance(value, list):
        return []
    output: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text:
            output.append(text)
    return output


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_string(value: Any) -> str:
    return str(value or "").strip()


def _coerce_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _first_text(*values: Any, default: str = "") -> str:
    for value in values:
        text = _safe_string(value)
        if text:
            return text
    return default


def _normalize_slug(value: Any) -> str:
    return _safe_string(value).strip().lower().replace(" ", "-")


def _normalize_domain(value: Any) -> str:
    domain = _safe_string(value).lower()
    if domain.startswith("http://"):
        domain = domain[7:]
    elif domain.startswith("https://"):
        domain = domain[8:]
    return domain.strip("/")


def _to_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def _normalize_agent_validation_records(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        return {}

    output: dict[str, dict[str, Any]] = {}
    for raw_agent, raw_record in value.items():
        agent = str(raw_agent or "").strip().lower()
        if not agent or not isinstance(raw_record, dict):
            continue

        record: dict[str, Any] = {
            "passed": _to_bool(raw_record.get("passed"), False),
            "query": str(raw_record.get("query") or "").strip(),
            "avg_relevance": round(_safe_float(raw_record.get("avg_relevance"), 0.0), 2),
            "result_count": max(0, _safe_int(raw_record.get("result_count"), 0)),
        }

        for key in ("tested_at", "top_source", "notes", "run_id", "source_id"):
            text = str(raw_record.get(key) or "").strip()
            if text:
                record[key] = text

        output[agent] = record
    return output


def _normalize_module_agent_assignments(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []

    output: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw_item in value:
        if not isinstance(raw_item, dict):
            continue

        module_key = str(raw_item.get("module_key") or "").strip().lower()
        agent_name = str(raw_item.get("agent_name") or raw_item.get("agent") or "").strip().lower()
        task_type = str(raw_item.get("task_type") or "custom").strip().lower() or "custom"
        if not module_key or not agent_name:
            continue

        dedupe_key = (module_key, agent_name, task_type)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        item: dict[str, Any] = {
            "module_key": module_key,
            "agent_name": agent_name,
            "task_type": task_type,
            "task_brief": str(raw_item.get("task_brief") or raw_item.get("instructions") or "").strip(),
            "status": str(raw_item.get("status") or "active").strip().lower() or "active",
        }

        capabilities = _normalize_string_list(raw_item.get("capabilities"))
        if capabilities:
            item["capabilities"] = capabilities

        for key in ("attached_at", "attached_by", "tested_at"):
            text = str(raw_item.get(key) or "").strip()
            if text:
                item[key] = text

        output.append(item)

    return output


def _normalize_brand(value: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    brand = _coerce_dict(value)
    fallback_map = _coerce_dict(fallback)
    return {
        "primary_color": _first_text(
            brand.get("primary_color"),
            fallback_map.get("primary_color"),
            default="#00f0ff",
        ),
        "accent_color": _first_text(
            brand.get("accent_color"),
            fallback_map.get("accent_color"),
            default="#8b5cf6",
        ),
        "background_color": _first_text(
            brand.get("background_color"),
            fallback_map.get("background_color"),
            default="#030712",
        ),
    }


def _normalize_public_profile(
    value: Any,
    *,
    fallback: dict[str, Any] | None = None,
    primary_domain: str,
    company_name: str,
    tenant_key: str,
) -> dict[str, Any]:
    profile = _coerce_dict(value)
    fallback_map = _coerce_dict(fallback)

    visibility = _first_text(profile.get("visibility"), fallback_map.get("visibility"), default="public").lower()
    if visibility not in {"public", "private"}:
        visibility = "public"

    claim_status = _first_text(
        profile.get("claim_status"),
        fallback_map.get("claim_status"),
        default="free_unclaimed",
    ).lower()
    if claim_status not in {
        "free_unclaimed",
        "claimed_pending",
        "claimed_active",
        "claimed_inactive",
    }:
        claim_status = "free_unclaimed"

    slug = _normalize_slug(_first_text(profile.get("slug"), fallback_map.get("slug"), default=tenant_key)) or tenant_key
    subdomain = (
        _normalize_slug(_first_text(profile.get("subdomain"), fallback_map.get("subdomain"), default=slug)) or slug
    )
    resolved_primary_domain = _normalize_domain(
        _first_text(profile.get("primary_domain"), fallback_map.get("primary_domain"), default=primary_domain)
    )

    return {
        "slug": slug,
        "subdomain": subdomain,
        "primary_domain": resolved_primary_domain,
        "canonical_domain": _normalize_domain(
            _first_text(profile.get("canonical_domain"), fallback_map.get("canonical_domain"))
        ),
        "headline": _first_text(profile.get("headline"), fallback_map.get("headline"), default=company_name),
        "summary": _first_text(
            profile.get("summary"),
            fallback_map.get("summary"),
            default=f"{company_name} public profile",
        ),
        "visibility": visibility,
        "claim_status": claim_status,
    }


def _normalize_ai_runtime(value: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    ai_runtime = _coerce_dict(value)
    fallback_map = _coerce_dict(fallback)

    return {
        "default_model": _first_text(
            ai_runtime.get("default_model"),
            fallback_map.get("default_model"),
            default="gpt-4o-mini",
        ),
        "fallback_models": _normalize_string_list(
            ai_runtime.get("fallback_models", fallback_map.get("fallback_models", []))
        ),
        "temperature": _safe_float(
            ai_runtime.get("temperature", fallback_map.get("temperature", 0.4)),
            _safe_float(fallback_map.get("temperature", 0.4), 0.4),
        ),
        "managed_connector_enabled": _to_bool(
            ai_runtime.get(
                "managed_connector_enabled",
                fallback_map.get("managed_connector_enabled", True),
            ),
            _to_bool(fallback_map.get("managed_connector_enabled", True), True),
        ),
        "byok_connector_enabled": _to_bool(
            ai_runtime.get(
                "byok_connector_enabled",
                fallback_map.get("byok_connector_enabled", False),
            ),
            _to_bool(fallback_map.get("byok_connector_enabled", False), False),
        ),
        "agent_validation_records": _normalize_agent_validation_records(
            ai_runtime.get(
                "agent_validation_records",
                fallback_map.get("agent_validation_records", {}),
            )
        ),
        "module_agent_assignments": _normalize_module_agent_assignments(
            ai_runtime.get(
                "module_agent_assignments",
                fallback_map.get("module_agent_assignments", []),
            )
        ),
    }


def _normalize_dashboard_visibility(value: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    visibility = _coerce_dict(value)
    fallback_map = _coerce_dict(fallback)
    visible_module_ids = _normalize_string_list(
        visibility.get("visible_module_ids", fallback_map.get("visible_module_ids", []))
    )

    customized = visibility.get("customized")
    if customized is None:
        customized = fallback_map.get("customized", False)

    return {
        "visible_module_ids": visible_module_ids,
        "customized": _to_bool(customized, False),
    }


class TenantSettingsService:
    def __init__(self):
        self._client: AsyncIOMotorClient = connection_manager.get_client(settings.MONGODB_URI)
        self._master_db: AsyncIOMotorDatabase = self._client[settings.MONGODB_DB]
        self._businesses: AsyncIOMotorCollection = self._master_db["onboarded_businesses"]

    def _tenant_db(self, tenant_id: str) -> AsyncIOMotorDatabase:
        return self._client[tenant_id]

    async def _read_brand_settings(self, tenant_id: str) -> dict[str, Any]:
        tenant_db = self._tenant_db(tenant_id)
        row = await tenant_db["brand_settings"].find_one({}, {"_id": 0})
        return row or {}

    async def _read_business_info(self, tenant_id: str) -> dict[str, Any]:
        tenant_db = self._tenant_db(tenant_id)
        row = await tenant_db["business_info"].find_one({}, {"_id": 0})
        return row or {}

    @staticmethod
    def _default_settings(tenant_id: str) -> dict[str, Any]:
        return {
            "tenant_id": tenant_id,
            "tenant_key": tenant_id,
            "company_name": tenant_id,
            "account_type": "business",
            "provisioning_mode": "full_tenant",
            "primary_domain": "",
            "industry": "",
            "business_type": "",
            "product_category": "",
            "business_contexts": [],
            "subscription_level": "starter",
            "enabled_modules": [],
            "enabled_features": [],
            "enabled_options": [],
            "enabled_plugins": [],
            "feature_flags": {},
            "languages": ["en"],
            "primary_language": "en",
            "country_code": "IN",
            "timezone": "Asia/Kolkata",
            "currencies": ["INR"],
            "primary_currency": "INR",
            "services": {},
            "payments": {},
            "shipping": {},
            "brand": {
                "primary_color": "#00f0ff",
                "accent_color": "#8b5cf6",
                "background_color": "#030712",
            },
            "public_profile": {
                "slug": tenant_id,
                "subdomain": tenant_id,
                "primary_domain": "",
                "canonical_domain": "",
                "headline": tenant_id,
                "summary": f"{tenant_id} public profile",
                "visibility": "public",
                "claim_status": "free_unclaimed",
            },
            "dashboard_visibility": {
                "visible_module_ids": [],
                "customized": False,
            },
            "ai_runtime": {
                "default_model": "gpt-4o-mini",
                "fallback_models": [],
                "temperature": 0.4,
                "managed_connector_enabled": True,
                "byok_connector_enabled": False,
                "agent_validation_records": {},
                "module_agent_assignments": [],
            },
            "updated_at": None,
            "updated_by": None,
        }

    async def get_settings(self, *, tenant_id: str) -> dict[str, Any]:
        master_row = await self._businesses.find_one({"tenant_id": tenant_id}) or {}
        business_info = await self._read_business_info(tenant_id)
        brand_info = await self._read_brand_settings(tenant_id)
        defaults = self._default_settings(tenant_id)

        settings_blob = _coerce_dict(master_row.get("settings")) or _coerce_dict(business_info.get("settings"))
        taxonomy = _coerce_dict(settings_blob.get("taxonomy")) or _coerce_dict(master_row.get("taxonomy")) or _coerce_dict(business_info.get("taxonomy"))
        locale_blob = _coerce_dict(settings_blob.get("locale")) or _coerce_dict(master_row.get("locale")) or _coerce_dict(business_info.get("locale"))
        settings_brand = _coerce_dict(settings_blob.get("brand"))
        master_brand = _coerce_dict(master_row.get("brand"))
        business_brand = _coerce_dict(business_info.get("brand"))
        settings_public_profile = _coerce_dict(settings_blob.get("public_profile"))
        master_public_profile = _coerce_dict(master_row.get("public_profile"))
        business_public_profile = _coerce_dict(business_info.get("public_profile"))
        settings_ai_runtime = _coerce_dict(settings_blob.get("ai_runtime"))
        business_ai_runtime = _coerce_dict(business_info.get("ai_runtime"))

        tenant_key = _first_text(
            settings_blob.get("tenant_key"),
            master_row.get("tenant_key"),
            business_info.get("tenant_key"),
            default=tenant_id,
        )
        company_name = _first_text(
            settings_blob.get("company_name"),
            master_row.get("company_name"),
            business_info.get("company_name"),
            default=defaults["company_name"],
        )
        primary_domain = _normalize_domain(
            _first_text(
                settings_blob.get("primary_domain"),
                master_row.get("primary_domain"),
                business_info.get("primary_domain"),
            )
        )

        brand = _normalize_brand(
            {
                "primary_color": _first_text(
                    settings_brand.get("primary_color"),
                    master_brand.get("primary_color"),
                    business_brand.get("primary_color"),
                    brand_info.get("primary_color"),
                    default=defaults["brand"]["primary_color"],
                ),
                "accent_color": _first_text(
                    settings_brand.get("accent_color"),
                    master_brand.get("accent_color"),
                    business_brand.get("accent_color"),
                    brand_info.get("accent_color"),
                    default=defaults["brand"]["accent_color"],
                ),
                "background_color": _first_text(
                    settings_brand.get("background_color"),
                    business_brand.get("background_color"),
                    brand_info.get("background_color"),
                    default=defaults["brand"]["background_color"],
                ),
            },
            defaults["brand"],
        )
        public_profile = _normalize_public_profile(
            settings_public_profile or master_public_profile or business_public_profile,
            fallback=defaults["public_profile"],
            primary_domain=primary_domain,
            company_name=company_name,
            tenant_key=tenant_key,
        )
        primary_domain = public_profile["primary_domain"] or primary_domain
        dashboard_visibility = _normalize_dashboard_visibility(
            settings_blob.get("dashboard_visibility"),
            defaults["dashboard_visibility"],
        )
        ai_runtime = _normalize_ai_runtime(
            settings_ai_runtime or business_ai_runtime,
            defaults["ai_runtime"],
        )

        languages = _normalize_string_list(
            settings_blob.get("languages")
            or locale_blob.get("languages")
            or defaults["languages"]
        ) or defaults["languages"]
        primary_language = _first_text(
            settings_blob.get("primary_language"),
            locale_blob.get("language_code"),
            defaults["primary_language"],
            default=languages[0],
        ).lower()
        if primary_language not in languages:
            languages.insert(0, primary_language)

        currencies = [
            item.upper()
            for item in (
                _normalize_string_list(
                    settings_blob.get("currencies")
                    or locale_blob.get("currencies")
                    or defaults["currencies"]
                )
                or defaults["currencies"]
            )
        ]
        primary_currency = _first_text(
            settings_blob.get("primary_currency"),
            locale_blob.get("primary_currency"),
            defaults["primary_currency"],
            default=currencies[0],
        ).upper()
        if primary_currency not in currencies:
            currencies.insert(0, primary_currency)

        response = {
            **defaults,
            "tenant_key": tenant_key,
            "company_name": company_name,
            "account_type": _first_text(
                settings_blob.get("account_type"),
                master_row.get("account_type"),
                business_info.get("account_type"),
                default=defaults["account_type"],
            ),
            "provisioning_mode": _first_text(
                settings_blob.get("provisioning_mode"),
                master_row.get("provisioning_mode"),
                business_info.get("provisioning_mode"),
                default=defaults["provisioning_mode"],
            ),
            "primary_domain": primary_domain,
            "industry": _first_text(settings_blob.get("industry"), taxonomy.get("industry")),
            "business_type": _first_text(settings_blob.get("business_type"), taxonomy.get("business_type")),
            "product_category": _first_text(
                settings_blob.get("product_category"),
                taxonomy.get("product_category"),
            ),
            "business_contexts": _normalize_string_list(
                settings_blob.get("business_contexts")
                or business_info.get("business_contexts")
                or master_row.get("business_contexts")
            ),
            "subscription_level": _first_text(
                settings_blob.get("subscription_level"),
                master_row.get("subscription_level"),
                business_info.get("subscription_level"),
                default=defaults["subscription_level"],
            ),
            "enabled_modules": _normalize_string_list(
                settings_blob.get("enabled_modules")
                or settings_blob.get("enabled_module_keys")
                or master_row.get("enabled_module_keys")
                or business_info.get("enabled_module_keys")
            ),
            "enabled_features": _normalize_string_list(
                settings_blob.get("enabled_features")
                or settings_blob.get("enabled_feature_keys")
                or master_row.get("enabled_feature_keys")
                or business_info.get("enabled_feature_keys")
            ),
            "enabled_options": _normalize_string_list(
                settings_blob.get("enabled_options")
                or settings_blob.get("enabled_option_keys")
                or master_row.get("enabled_option_keys")
                or business_info.get("enabled_option_keys")
            ),
            "enabled_plugins": _normalize_string_list(
                settings_blob.get("enabled_plugins")
                or settings_blob.get("enabled_plugin_keys")
                or master_row.get("enabled_plugin_keys")
                or business_info.get("enabled_plugin_keys")
            ),
            "feature_flags": settings_blob.get("feature_flags")
            if isinstance(settings_blob.get("feature_flags"), dict)
            else defaults["feature_flags"],
            "languages": languages,
            "primary_language": primary_language,
            "country_code": _first_text(
                settings_blob.get("country_code"),
                locale_blob.get("country_code"),
                defaults["country_code"],
            ).upper(),
            "timezone": _first_text(
                settings_blob.get("timezone"),
                locale_blob.get("timezone"),
                default=defaults["timezone"],
            ),
            "currencies": currencies,
            "primary_currency": primary_currency,
            "services": settings_blob.get("services") if isinstance(settings_blob.get("services"), dict) else {},
            "payments": settings_blob.get("payments") if isinstance(settings_blob.get("payments"), dict) else {},
            "shipping": settings_blob.get("shipping") if isinstance(settings_blob.get("shipping"), dict) else {},
            "brand": brand,
            "public_profile": public_profile,
            "dashboard_visibility": dashboard_visibility,
            "ai_runtime": ai_runtime,
            "updated_at": settings_blob.get("updated_at")
            or master_row.get("updated_at")
            or business_info.get("updated_at"),
            "updated_by": settings_blob.get("updated_by") or master_row.get("updated_by") or business_info.get("updated_by"),
        }
        return BsonConverter.convert(response)

    async def _upsert_singleton(
        self,
        *,
        collection: AsyncIOMotorCollection,
        payload: dict[str, Any],
    ) -> None:
        existing = await collection.find_one({}, {"_id": 1})
        if existing and existing.get("_id") is not None:
            await collection.update_one({"_id": existing["_id"]}, {"$set": payload})
        else:
            await collection.insert_one(payload)

    async def update_settings(
        self,
        *,
        tenant_id: str,
        payload: dict[str, Any],
        updated_by: str,
    ) -> dict[str, Any]:
        current = await self.get_settings(tenant_id=tenant_id)
        now = _now()

        merged = {**current}
        merged.update({k: v for k, v in payload.items() if k != "tenant_id"})
        merged["tenant_id"] = tenant_id
        merged["updated_at"] = now
        merged["updated_by"] = updated_by

        defaults = self._default_settings(tenant_id)
        tenant_key = _first_text(merged.get("tenant_key"), current.get("tenant_key"), default=tenant_id)
        company_name = _first_text(merged.get("company_name"), current.get("company_name"), default=tenant_id)
        account_type = _first_text(merged.get("account_type"), current.get("account_type"), default="business").lower()
        provisioning_mode = _first_text(
            merged.get("provisioning_mode"),
            current.get("provisioning_mode"),
            default="full_tenant",
        ).lower()
        primary_domain = _normalize_domain(_first_text(merged.get("primary_domain"), current.get("primary_domain")))
        subscription_level = _first_text(
            merged.get("subscription_level"),
            current.get("subscription_level"),
            default="starter",
        ).lower()

        merged["business_contexts"] = _normalize_string_list(merged.get("business_contexts"))
        merged["enabled_modules"] = _normalize_string_list(
            merged.get("enabled_modules") or merged.get("enabled_module_keys")
        )
        merged["enabled_features"] = _normalize_string_list(
            merged.get("enabled_features") or merged.get("enabled_feature_keys")
        )
        merged["enabled_options"] = _normalize_string_list(
            merged.get("enabled_options") or merged.get("enabled_option_keys")
        )
        merged["enabled_plugins"] = _normalize_string_list(
            merged.get("enabled_plugins") or merged.get("enabled_plugin_keys")
        )
        merged["languages"] = _normalize_string_list(merged.get("languages")) or ["en"]
        merged["primary_language"] = _first_text(
            merged.get("primary_language"),
            current.get("primary_language"),
            default=merged["languages"][0],
        ).lower()
        if merged["primary_language"] not in merged["languages"]:
            merged["languages"].insert(0, merged["primary_language"])

        merged["country_code"] = _first_text(
            merged.get("country_code"),
            current.get("country_code"),
            default=defaults["country_code"],
        ).upper()
        merged["timezone"] = _first_text(
            merged.get("timezone"),
            current.get("timezone"),
            default=defaults["timezone"],
        )
        merged["currencies"] = [item.upper() for item in (_normalize_string_list(merged.get("currencies")) or ["INR"])]
        merged["primary_currency"] = _first_text(
            merged.get("primary_currency"),
            current.get("primary_currency"),
            default=merged["currencies"][0],
        ).upper()
        if merged["primary_currency"] not in merged["currencies"]:
            merged["currencies"].insert(0, merged["primary_currency"])

        merged["brand"] = _normalize_brand(merged.get("brand"), current.get("brand"))
        merged["public_profile"] = _normalize_public_profile(
            merged.get("public_profile"),
            fallback=current.get("public_profile"),
            primary_domain=primary_domain,
            company_name=company_name,
            tenant_key=tenant_key,
        )
        primary_domain = merged["public_profile"].get("primary_domain") or primary_domain
        merged["dashboard_visibility"] = _normalize_dashboard_visibility(
            merged.get("dashboard_visibility"),
            current.get("dashboard_visibility"),
        )
        merged["ai_runtime"] = _normalize_ai_runtime(merged.get("ai_runtime"), current.get("ai_runtime"))

        taxonomy = {
            "industry": _first_text(merged.get("industry")),
            "business_type": _first_text(merged.get("business_type")),
            "product_category": _first_text(merged.get("product_category")),
        }

        locale = {
            "language_code": merged["primary_language"],
            "languages": merged["languages"],
            "country_code": merged["country_code"],
            "timezone": merged["timezone"],
            "currencies": merged["currencies"],
            "primary_currency": merged["primary_currency"],
        }

        settings_blob = {
            "tenant_key": tenant_key,
            "company_name": company_name,
            "account_type": account_type,
            "provisioning_mode": provisioning_mode,
            "primary_domain": primary_domain,
            "industry": taxonomy["industry"],
            "business_type": taxonomy["business_type"],
            "product_category": taxonomy["product_category"],
            "taxonomy": taxonomy,
            "business_contexts": merged["business_contexts"],
            "subscription_level": subscription_level,
            "enabled_modules": merged["enabled_modules"],
            "enabled_features": merged["enabled_features"],
            "enabled_options": merged["enabled_options"],
            "enabled_plugins": merged["enabled_plugins"],
            "feature_flags": merged.get("feature_flags") if isinstance(merged.get("feature_flags"), dict) else {},
            "locale": locale,
            "languages": merged["languages"],
            "primary_language": merged["primary_language"],
            "country_code": merged["country_code"],
            "timezone": merged["timezone"],
            "currencies": merged["currencies"],
            "primary_currency": merged["primary_currency"],
            "services": merged.get("services") if isinstance(merged.get("services"), dict) else {},
            "payments": merged.get("payments") if isinstance(merged.get("payments"), dict) else {},
            "shipping": merged.get("shipping") if isinstance(merged.get("shipping"), dict) else {},
            "brand": merged["brand"],
            "public_profile": merged["public_profile"],
            "dashboard_visibility": merged["dashboard_visibility"],
            "ai_runtime": merged["ai_runtime"],
            "updated_at": now,
            "updated_by": updated_by,
        }

        await self._businesses.update_one(
            {"tenant_id": tenant_id},
            {
                "$set": {
                    "tenant_id": tenant_id,
                    "tenant_key": tenant_key,
                    "company_name": settings_blob["company_name"],
                    "account_type": account_type,
                    "provisioning_mode": provisioning_mode,
                    "subscription_level": subscription_level,
                    "primary_domain": settings_blob["primary_domain"],
                    "taxonomy": taxonomy,
                    "business_contexts": merged["business_contexts"],
                    "business_type": taxonomy["business_type"],
                    "product_category": taxonomy["product_category"],
                    "locale": locale,
                    "brand": {
                        "primary_color": settings_blob["brand"]["primary_color"],
                        "accent_color": settings_blob["brand"]["accent_color"],
                        "background_color": settings_blob["brand"]["background_color"],
                    },
                    "public_profile": merged["public_profile"],
                    "enabled_module_keys": merged["enabled_modules"],
                    "enabled_feature_keys": merged["enabled_features"],
                    "enabled_option_keys": merged["enabled_options"],
                    "enabled_plugin_keys": merged["enabled_plugins"],
                    "settings": settings_blob,
                    "updated_at": now,
                    "updated_by": updated_by,
                },
                "$setOnInsert": {
                    "created_at": now,
                    "status": "onboarding_complete",
                },
            },
            upsert=True,
        )

        tenant_db = self._tenant_db(tenant_id)
        await self._upsert_singleton(
            collection=tenant_db["brand_settings"],
            payload={
                "business_name": company_name,
                "display_name": company_name,
                "primary_color": settings_blob["brand"]["primary_color"],
                "accent_color": settings_blob["brand"]["accent_color"],
                "background_color": settings_blob["brand"]["background_color"],
                "updated_at": now,
                "updated_by": updated_by,
            },
        )
        await self._upsert_singleton(
            collection=tenant_db["business_info"],
            payload={
                "tenant_id": tenant_id,
                "tenant_key": tenant_key,
                "company_name": settings_blob["company_name"],
                "account_type": account_type,
                "provisioning_mode": provisioning_mode,
                "subscription_level": subscription_level,
                "primary_domain": settings_blob["primary_domain"],
                "taxonomy": taxonomy,
                "business_contexts": merged["business_contexts"],
                "enabled_module_keys": merged["enabled_modules"],
                "enabled_feature_keys": merged["enabled_features"],
                "enabled_option_keys": merged["enabled_options"],
                "enabled_plugin_keys": merged["enabled_plugins"],
                "locale": locale,
                "public_profile": merged["public_profile"],
                "brand": settings_blob["brand"],
                "ai_runtime": merged["ai_runtime"],
                "settings": settings_blob,
                "status": "onboarding_complete",
                "updated_at": now,
                "updated_by": updated_by,
            },
        )

        return await self.get_settings(tenant_id=tenant_id)


_tenant_settings_service: TenantSettingsService | None = None


def get_tenant_settings_service() -> TenantSettingsService:
    global _tenant_settings_service
    if _tenant_settings_service is None:
        _tenant_settings_service = TenantSettingsService()
    return _tenant_settings_service
