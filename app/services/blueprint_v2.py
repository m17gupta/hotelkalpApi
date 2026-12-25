from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, Literal

from pymongo import ReturnDocument

from app.schemas.blueprint_v2 import (
    BlueprintMigrationResult,
    BlueprintV2,
    CMSBlueprintConfig,
    CMSConfiguration,
    CommerceBlueprintConfig,
    CommerceConfiguration,
    HotelBlueprintConfig,
    HotelConfiguration,
    TravelBlueprintConfig,
    ClinicBlueprintConfig,
    ClinicConfiguration,
    SeoConfig,
    AiContextConfig,
    ExperienceConfig,
)

COLLECTION = "business_blueprints_v2"
HISTORY_COLLECTION = "business_blueprint_history"
AUDIT_COLLECTION = "business_audit_events"
ALLOWED_SECTIONS = {
    "business", "platform", "experience", "localization", "seo",
    "integrations", "verticals", "aiContext", "header", "public_navigation",
}
SECRET_KEYS = {"password", "secret", "apikey", "api_key", "privatekey", "token", "accesstoken"}

VERTICAL_ALIASES = {"ecommerce": "commerce", "e-commerce": "commerce", "publishing": "cms"}

# VERTICAL_DEFAULTS now sourced from typed models — guarantees schema alignment
VERTICAL_DEFAULTS: dict[str, dict[str, Any]] = {
    "cms": CMSBlueprintConfig(configuration=CMSConfiguration()).model_dump(mode="json"),
    "commerce": CommerceBlueprintConfig(configuration=CommerceConfiguration()).model_dump(mode="json"),
    "hotel": HotelBlueprintConfig(configuration=HotelConfiguration()).model_dump(mode="json"),
    "travel": TravelBlueprintConfig().model_dump(mode="json"),
    "clinic": ClinicBlueprintConfig(configuration=ClinicConfiguration()).model_dump(mode="json"),
}


class BlueprintVersionConflict(RuntimeError):
    pass


def _pick(payload: dict[str, Any], paths: list[tuple[str, ...]], default: Any = None) -> tuple[Any, list[str]]:
    found: list[tuple[str, Any]] = []
    for path in paths:
        value: Any = payload
        for segment in path:
            if not isinstance(value, dict) or segment not in value:
                value = None
                break
            value = value[segment]
        if value not in (None, "", [], {}):
            found.append((".".join(path), value))
    warnings = []
    if len({repr(value) for _, value in found}) > 1:
        warnings.append(f"Conflicting legacy values found for {', '.join(path for path, _ in found)}; first active path won.")
    return (deepcopy(found[0][1]) if found else deepcopy(default), warnings)


def _normalize_localization(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    languages = source.get("languages", [])
    default_language = source.get("defaultLanguage") or source.get("default_language") or "en"
    if isinstance(languages, dict):
        default_language = languages.get("default") or default_language
        languages = languages.get("available") or []
    currencies = source.get("currencies", source.get("currency", []))
    default_currency = source.get("defaultCurrency") or source.get("default_currency") or "INR"
    if isinstance(currencies, dict):
        default_currency = currencies.get("default") or default_currency
        currencies = currencies.get("available") or []

    def normalize_items(items: Any, default_code: str) -> list[dict[str, Any]]:
        normalized = []
        for item in items if isinstance(items, list) else []:
            if isinstance(item, str):
                normalized.append({"code": item, "enabled": True})
            elif isinstance(item, dict) and item.get("code"):
                normalized.append({**item, "enabled": item.get("enabled", item.get("isEnabled", True))})
        if default_code and not any(str(item.get("code")) == str(default_code) for item in normalized):
            normalized.insert(0, {"code": default_code, "enabled": True})
        return normalized

    formatting = source.get("formatting") if isinstance(source.get("formatting"), dict) else {}
    return {
        "defaultLanguage": str(default_language),
        "languages": normalize_items(languages, str(default_language)),
        "defaultCurrency": str(default_currency),
        "currencies": normalize_items(currencies, str(default_currency)),
        "formatting": formatting,
        "timezone": source.get("timezone") or "Asia/Kolkata",
        "country": source.get("country") or "IN",
    }


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _flag_map(value: Any) -> dict[str, bool]:
    if isinstance(value, dict):
        return {str(key): bool(enabled) for key, enabled in value.items()}
    if isinstance(value, str):
        value = [value]
    return {str(key): True for key in value or [] if key} if isinstance(value, list) else {}


def _normalize_legacy_commerce(value: Any) -> dict[str, Any]:
    """Project current Admin commerce fields into the typed V2 configuration.

    Domain records stay in their stateRef collections and credential material
    stays in the legacy/vault projection; V2 stores behavior and references.
    """
    source = deepcopy(value) if isinstance(value, dict) else {}
    payments = source.get("payments") if isinstance(source.get("payments"), dict) else {}
    legacy_payments = source.get("paymentProviders") if isinstance(source.get("paymentProviders"), dict) else {}
    if legacy_payments.get("gateways"):
        payments["providers"] = [{
            "provider": row.get("provider") or row.get("id"),
            "enabled": bool(row.get("enabled", False)),
            "mode": "test" if row.get("testMode", True) else "live",
            "credentialRef": row.get("credentialRef"),
        } for row in legacy_payments["gateways"] if isinstance(row, dict) and (row.get("provider") or row.get("id"))]
    source["payments"] = payments

    shipping = source.get("shipping") if isinstance(source.get("shipping"), dict) else {}
    legacy_shipping = source.get("shippingProviders") if isinstance(source.get("shippingProviders"), dict) else {}
    provider_rows = legacy_shipping.get("providers") or legacy_shipping.get("carriers") or []
    if provider_rows:
        shipping["providers"] = [{
            "provider": row.get("provider") or row.get("providerKey") or row.get("id"),
            "enabled": bool(row.get("enabled", False)),
            "mode": "test" if row.get("testMode", True) else "live",
            "credentialRef": row.get("credentialRef"),
        } for row in provider_rows if isinstance(row, dict) and (row.get("provider") or row.get("providerKey") or row.get("id"))]
    regions = source.get("shippingRegions") if isinstance(source.get("shippingRegions"), dict) else {}
    threshold = (regions.get("freeShipping") or {}).get("threshold") if isinstance(regions.get("freeShipping"), dict) else None
    if shipping.get("freeShippingThresholdMinor") is None and threshold is not None:
        shipping["freeShippingThresholdMinor"] = int(round(float(threshold) * 100))
    if shipping.get("freeShippingThreshold") is None and threshold is not None:
        shipping["freeShippingThreshold"] = float(threshold)
    if "localFulfillment" in regions and "localFulfillment" not in shipping:
        shipping["localFulfillment"] = regions["localFulfillment"]
    if "zones" in regions and "zones" not in shipping:
        shipping["zones"] = regions["zones"]
    source["shipping"] = shipping

    currency_tax = source.get("currenciesTaxes") if isinstance(source.get("currenciesTaxes"), dict) else {}
    currency = currency_tax.get("currency") if isinstance(currency_tax.get("currency"), dict) else {}
    tax = source.get("tax") if isinstance(source.get("tax"), dict) else {}
    legacy_tax = currency_tax.get("tax") if isinstance(currency_tax.get("tax"), dict) else {}
    if legacy_tax:
        if "taxRules" in legacy_tax and "taxRules" not in tax:
            tax["taxRules"] = legacy_tax["taxRules"]
        if "pricesIncludeTax" in legacy_tax and "pricesIncludeTax" not in tax:
            tax["pricesIncludeTax"] = legacy_tax["pricesIncludeTax"]
    source["tax"] = tax

    pricing = source.get("pricing") if isinstance(source.get("pricing"), dict) else {}
    if currency.get("baseCurrency"):
        pricing.setdefault("baseCurrency", currency["baseCurrency"])
    if "pricesIncludeTax" in tax:
        pricing.setdefault("pricesIncludeTax", bool(tax["pricesIncludeTax"]))
    source["pricing"] = pricing
    return source


def compose_verticals(packs: Any, payload: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    raw = [packs] if isinstance(packs, str) else packs if isinstance(packs, list) else []
    selected = ["cms"]
    for item in raw:
        key = VERTICAL_ALIASES.get(str(item).strip().lower(), str(item).strip().lower())
        if key in VERTICAL_DEFAULTS and key not in selected:
            selected.append(key)
    # Older shared Blueprint templates contain a populated commerce defaults
    # section even for CMS-only tenants. An explicit pack selection is
    # authoritative; infer commerce from its section only when packs are absent.
    if not raw and (payload.get("commerce") or payload.get("ecommerce")):
        if "commerce" not in selected:
            selected.append("commerce")

    verticals: dict[str, Any] = {}
    for key in selected:
        legacy = payload.get(key) or (payload.get("ecommerce") if key == "commerce" else {}) or {}
        if key == "commerce":
            legacy = _normalize_legacy_commerce(legacy)
        verticals[key] = _deep_merge(VERTICAL_DEFAULTS[key], {"configuration": legacy})
    return selected, verticals


def extend_blueprint(blueprint: BlueprintV2) -> BlueprintV2:
    """Apply current vertical contracts to both newly generated and stored V2 documents."""
    data = blueprint.model_dump(mode="json")
    existing_verticals = data.get("verticals", {})
    payload = {
        key: value.get("configuration", {})
        for key, value in existing_verticals.items()
        if isinstance(value, dict)
    }
    packs, composed = compose_verticals(data.get("platform", {}).get("packs", []), payload)
    for key, value in existing_verticals.items():
        if key in composed and isinstance(value, dict):
            composed[key] = _deep_merge(composed[key], value)
        elif key not in composed:
            composed[key] = value
    data["platform"]["packs"] = packs
    data["verticals"] = composed

    # Ensure aiContext has typed defaults merged with stored values
    stored_ai = data.get("aiContext", {})
    if isinstance(stored_ai, dict):
        defaults = {
            "businessSummary": "",
            "objectives": [],
            "constraints": [],
            "enabledVerticals": packs,
            "allowedDataScopes": [f"{pack}.read" for pack in packs],
        }
        merged = _deep_merge(defaults, stored_ai)
        # Ensure enabledVerticals is always current
        merged["enabledVerticals"] = packs
        data["aiContext"] = merged

    # Ensure enabled_features and enabled_modules reflect platform features/modules
    platform_features = data.get("platform", {}).get("features", {})
    if isinstance(platform_features, dict) and platform_features:
        active_features = [k for k, v in platform_features.items() if bool(v)]
        current_features = data.get("enabled_features") or []
        data["enabled_features"] = list(dict.fromkeys(current_features + active_features))

    platform_modules = data.get("platform", {}).get("modules", {})
    if isinstance(platform_modules, dict) and platform_modules:
        active_modules = [k for k, v in platform_modules.items() if bool(v)]
        current_modules = data.get("enabled_modules") or []
        data["enabled_modules"] = list(dict.fromkeys(current_modules + active_modules))

    return BlueprintV2.model_validate(data)


def _ensure_default_seo(seo_data: dict[str, Any] | None) -> dict[str, Any]:
    """Return SEO config with defaults for any missing fields during migration."""
    if not seo_data or not isinstance(seo_data, dict):
        return SeoConfig().model_dump(mode="json")
    defaults = SeoConfig().model_dump(mode="json")
    merged = _deep_merge(defaults, seo_data)
    return merged


def _ensure_default_ai_context(ai_data: dict[str, Any] | None, packs: list[str]) -> dict[str, Any]:
    """Return AI context with defaults for any missing fields during migration."""
    if not ai_data or not isinstance(ai_data, dict):
        return AiContextConfig(
            enabledVerticals=packs,
            allowedDataScopes=[f"{p}.read" for p in packs],
        ).model_dump(mode="json")
    defaults = AiContextConfig(
        enabledVerticals=packs,
        allowedDataScopes=[f"{p}.read" for p in packs],
    ).model_dump(mode="json")
    merged = _deep_merge(defaults, ai_data)
    merged["enabledVerticals"] = packs
    merged["allowedDataScopes"] = [f"{p}.read" for p in packs]
    return merged


def _normalize_integrations(integrations: Any) -> dict[str, Any]:
    """
    Convert legacy integration data to canonical IntegrationConfig format.

    Legacy format: {"credentialRefs": {"media": "secret://...", "payments": "secret://..."}}
    Canonical format: {"media": {"provider": "cloudinary", "credentialRef": "secret://..."}, ...}
    """
    if not integrations or not isinstance(integrations, dict):
        return {}

    # If already in canonical format (has provider entries), return as-is
    refs = integrations.get("credentialRefs", {})
    if not isinstance(refs, dict):
        refs = {}

    # Check if any canonical provider entries already exist
    canonical_keys = {"media", "email", "payments", "shipping", "analytics", "sms", "maps", "appointments", "channelManager"}
    has_provider_entries = any(
        isinstance(integrations.get(k), dict) and "provider" in integrations[k]
        for k in canonical_keys
    )
    if has_provider_entries:
        integrations.pop("credentialRefs", None)
        return integrations

    # Map credential key names to default provider names
    _DEFAULT_PROVIDER = {
        "media": "cloudinary",
        "email": "smtp",
        "payments": "razorpay",
        "shipping": "shiprocket",
        "analytics": "platform-default",
        "sms": "configured-sms",
        "maps": "google-maps",
        "appointments": "kalp-clinic",
        "channelManager": "configured-channel-manager",
    }

    result = {}
    # Copy over any already-canonical entries
    for key in canonical_keys:
        entry = integrations.get(key)
        if isinstance(entry, dict) and "provider" in entry:
            result[key] = entry

    # Convert credentialRefs to canonical provider entries
    for key, ref in refs.items():
        if key in result:
            continue  # Already has a canonical entry
        provider = _DEFAULT_PROVIDER.get(key, key)
        result[key] = {
            "provider": provider,
            "enabled": True,
            "mode": "test",
            "credentialRef": ref,
        }

    # Remove legacy credentialRefs key from extra fields to avoid property conflict
    result.pop("credentialRefs", None)
    return result


def migrate_v1_to_v2(document: dict[str, Any], *, tenant_id: str, tenant_slug: str) -> BlueprintMigrationResult:
    payload = deepcopy(document.get("payload") if isinstance(document.get("payload"), dict) else document)
    name, name_warnings = _pick(payload, [("businessProfile", "businessInfo", "name"), ("businessProfile", "companyInfo", "name"), ("business_label",), ("business_name",)], tenant_slug)
    public_theme, public_warnings = _pick(payload, [("brandAssets", "public_theme"), ("public_theme",)], {})
    admin_theme, admin_warnings = _pick(payload, [("brandAssets", "admin_theme"), ("admin_theme",), ("admin_theme_config",)], {})
    raw_packs = payload.get("vertical_packs") or payload.get("enabled_modules") or ["cms"]
    packs, verticals = compose_verticals(raw_packs, payload)
    profile = payload.get("businessProfile") if isinstance(payload.get("businessProfile"), dict) else {}
    business_info = profile.get("businessInfo") if isinstance(profile.get("businessInfo"), dict) else {}
    company_info = profile.get("companyInfo") if isinstance(profile.get("companyInfo"), dict) else {}
    communications = profile.get("communications") if isinstance(profile.get("communications"), dict) else {}
    contact_info = profile.get("contactInfo") if isinstance(profile.get("contactInfo"), dict) else {}
    legacy_contact = profile.get("contact") if isinstance(profile.get("contact"), dict) else {}

    # Build experience with typed defaults
    exp_defaults = ExperienceConfig().model_dump(mode="json")
    experience = _deep_merge(
        exp_defaults,
        {"public": {"theme": public_theme}, "admin": {"theme": admin_theme}},
    )

    # Build SEO with typed defaults
    seo_raw = payload.get("seo", {})
    seo = _ensure_default_seo(seo_raw if isinstance(seo_raw, dict) else {})

    # Build aiContext with typed defaults
    ai_raw = payload.get("aiContext", {})
    ai_context = _ensure_default_ai_context(
        ai_raw if isinstance(ai_raw, dict) else {},
        packs,
    )

    # Build integrations mapping legacy V1 mediaConfiguration/smtpDetails
    integrations_raw = payload.get("integrations") if isinstance(payload.get("integrations"), dict) else {}
    media_conf = payload.get("mediaConfiguration")
    if isinstance(media_conf, dict):
        provider = media_conf.get("selectedProvider") or "cloudinary"
        enabled = media_conf.get("enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.lower() == "true"
        media_integ = {
            "provider": provider,
            "enabled": enabled,
            "mode": media_conf.get("mode") or "test",
            "credentialRef": media_conf.get("credentialRef") or f"secret://tenant/{tenant_slug}/media/default"
        }
        if provider == "cloudinary" and "cloudinary" in media_conf:
            media_integ.update(media_conf["cloudinary"])
        elif provider == "s3" and "s3" in media_conf:
            media_integ.update(media_conf["s3"])
        integrations_raw["media"] = media_integ

    smtp_conf = payload.get("smtpDetails")
    if isinstance(smtp_conf, dict):
        enabled = smtp_conf.get("enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.lower() == "true"
        email_integ = {
            "provider": "smtp",
            "enabled": enabled,
            "mode": "test",
            "credentialRef": smtp_conf.get("credentialRef") or f"secret://tenant/{tenant_slug}/email/transactional"
        }
        email_integ.update({
            k: v for k, v in smtp_conf.items()
            if k not in {"enabled", "credentialRef"}
        })
        integrations_raw["email"] = email_integ

    blueprint = BlueprintV2.model_validate({
        "metadata": {"schemaVersion": "2.0.0", "blueprintVersion": 1, "migratedFrom": str(document.get("version", 1))},
        "tenant": {"id": tenant_id, "slug": tenant_slug, "agencySlug": payload.get("agency_slug")},
        "business": {
            "name": str(name),
            "legalName": business_info.get("legalName") or company_info.get("legalName"),
            "businessType": payload.get("business_type") or company_info.get("businessType"),
            "industry": business_info.get("industry") or company_info.get("industry") or payload.get("industry"),
            "contact": {
                "contactInfo": _deep_merge({
                    "primaryPhone": legacy_contact.get("phone", ""),
                    "website": legacy_contact.get("website", ""),
                    "address": legacy_contact.get("address", ""),
                }, contact_info),
                "communications": _deep_merge({
                    "primaryEmail": legacy_contact.get("email", ""),
                    "supportEmail": legacy_contact.get("supportEmail", ""),
                }, communications),
            },
            "brand": payload.get("brandValue", {}),
        },
        "platform": {
            "packs": packs,
            "modules": _flag_map(payload.get("modules") or payload.get("enabled_modules")),
            "features": _flag_map(payload.get("enabled_features")),
        },
        "experience": experience,
        "localization": _normalize_localization(payload.get("localization", {})),
        "seo": seo,
        "integrations": _normalize_integrations(integrations_raw),
        "verticals": verticals,
        "aiContext": ai_context,
        "permalinkDetails": payload.get("permalinkDetails") or (seo.get("permalinks", {}) if isinstance(seo, dict) else {}),
        "mediaConfiguration": media_conf,
        "smtpDetails": smtp_conf,
        "features": payload.get("features") or document.get("features") or {},
        "features_gated": payload.get("features_gated", document.get("features_gated", True)),
        "feature_gating_version": payload.get("feature_gating_version", document.get("feature_gating_version", 2)),
    })
    return BlueprintMigrationResult(blueprint=blueprint, warnings=name_warnings + public_warnings + admin_warnings)


def serialize_v2_as_v1(blueprint: BlueprintV2) -> dict[str, Any]:
    data = blueprint.model_dump(mode="json")
    cms = data["verticals"].get("cms") or {}
    commerce = data["verticals"].get("commerce") or {}

    # Map V2 integrations back to V1 compatibility fields
    integrations = data.get("integrations") or {}
    media_config = {}
    media_integ = integrations.get("media")
    if isinstance(media_integ, dict):
        provider = media_integ.get("provider") or "cloudinary"
        media_config = {
            "selectedProvider": provider,
            "enabled": media_integ.get("enabled", True),
            "mode": media_integ.get("mode") or "test",
            "credentialRef": media_integ.get("credentialRef") or "",
        }
        if provider == "cloudinary":
            media_config["cloudinary"] = {
                "cloudName": media_integ.get("cloudName") or "",
                "apiKey": media_integ.get("apiKey") or "",
                "apiSecret": media_integ.get("apiSecret") or "",
            }
        elif provider == "s3":
            media_config["s3"] = {
                "bucketName": media_integ.get("bucketName") or "",
                "region": media_integ.get("region") or "",
                "accessKeyId": media_integ.get("accessKeyId") or "",
                "secretAccessKey": media_integ.get("secretAccessKey") or "",
                "endpoint": media_integ.get("endpoint") or "",
            }

    smtp_details = {}
    email_integ = integrations.get("email")
    if isinstance(email_integ, dict):
        smtp_details = {
            "enabled": email_integ.get("enabled", True),
            "credentialRef": email_integ.get("credentialRef") or "",
        }
        smtp_details.update({
            k: v for k, v in email_integ.items()
            if k not in {"provider", "enabled", "mode", "credentialRef"}
        })

    return {
        "document_key": "blueprint",
        "version": data["metadata"]["blueprintVersion"],
        "payload": {
            "tenant_id": data["tenant"]["id"],
            "tenant_slug": data["tenant"]["slug"],
            "business_label": data["business"]["name"],
            "businessProfile": {
                "businessInfo": {
                    "name": data["business"]["name"],
                    "legalName": data["business"].get("legalName"),
                    "industry": data["business"].get("industry"),
                },
                "contactInfo": data["business"].get("contact", {}).get("contactInfo", {}),
                "communications": data["business"].get("contact", {}).get("communications", {}),
            },
            "business_type": data["business"].get("businessType"),
            "admin_email": data["business"].get("contact", {}).get("communications", {}).get("primaryEmail"),
            "vertical_packs": data["platform"]["packs"],
            "enabled_modules": [key for key, enabled in data["platform"]["modules"].items() if enabled] or data["platform"]["packs"],
            "enabled_features": [key for key, enabled in data["platform"]["features"].items() if enabled],
            "brandAssets": {
                "public_theme": data["experience"]["public"].get("theme", {}),
                "admin_theme": data["experience"]["admin"].get("theme", {}),
            },
            "localization": {
                "languages": {
                    "default": data["localization"]["defaultLanguage"],
                    "available": data["localization"]["languages"],
                },
                "currencies": {
                    "default": data["localization"]["defaultCurrency"],
                    "available": data["localization"]["currencies"],
                },
                "timezone": data["localization"]["timezone"],
                "country": data["localization"]["country"],
            },
            "seo": data["seo"],
            "permalinkDetails": data.get("permalinkDetails") or (data.get("seo", {}).get("permalinks", {}) if isinstance(data.get("seo"), dict) else {}),
            "integrations": data["integrations"],
            "mediaConfiguration": media_config,
            "smtpDetails": smtp_details,
            "cms": cms.get("configuration", {}),
            "commerce": commerce.get("configuration", {}),
            "aiContext": data["aiContext"],
            "features": data.get("features", {}),
            "features_gated": data.get("features_gated", True),
            "feature_gating_version": data.get("feature_gating_version", 2),
        },
        "features": data.get("features", {}),
        "features_gated": data.get("features_gated", True),
        "feature_gating_version": data.get("feature_gating_version", 2),
    }


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: ("[REDACTED]" if str(key).lower() in SECRET_KEYS else _redact(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def project_view(blueprint: BlueprintV2, view: Literal["canonical", "legacy", "ai-safe", "public", "admin"]) -> dict[str, Any]:
    if view == "legacy":
        return _redact(serialize_v2_as_v1(blueprint))
    data = blueprint.model_dump(mode="json")
    if view == "canonical" or view == "admin":
        return _redact(data)
    allowed = {"metadata", "tenant", "business", "platform", "experience", "localization", "seo", "verticals", "aiContext"}
    safe = {key: data[key] for key in allowed if key in data}
    safe.pop("integrations", None)
    if view == "public":
        safe.pop("aiContext", None)
        safe["tenant"].pop("primaryAdminEmail", None)
    return _redact(safe)


class BlueprintService:
    def __init__(self, database: Any):
        self.db = database

    def get(self, tenant_id: str) -> BlueprintV2 | None:
        row = self.db[COLLECTION].find_one({"tenant.id": tenant_id}, {"_id": 0})
        return extend_blueprint(BlueprintV2.model_validate(row)) if row else None

    def create_or_migrate(self, *, tenant_id: str, tenant_slug: str) -> BlueprintMigrationResult:
        current = self.get(tenant_id)
        if current:
            return BlueprintMigrationResult(blueprint=current)
        result = migrate_v1_to_v2({}, tenant_id=tenant_id, tenant_slug=tenant_slug)
        self.db[COLLECTION].replace_one({"tenant.id": tenant_id}, result.blueprint.model_dump(mode="json"), upsert=True)
        return result

    def patch_section(self, *, tenant_id: str, actor_id: str, section: str, value: dict[str, Any], expected_version: int) -> BlueprintV2:
        if section not in ALLOWED_SECTIONS:
            raise ValueError(f"Unsupported Blueprint section '{section}'.")
        current = self.get(tenant_id)
        if not current:
            raise LookupError("Blueprint V2 not found.")
        if current.metadata.blueprintVersion != expected_version:
            raise BlueprintVersionConflict("Blueprint version does not match expectedVersion.")
        self.db[HISTORY_COLLECTION].insert_one({**current.model_dump(mode="json"), "recordedAt": datetime.now(UTC), "recordedBy": actor_id})
        next_version = expected_version + 1
        updated = self.db[COLLECTION].find_one_and_update(
            {"tenant.id": tenant_id, "metadata.blueprintVersion": expected_version},
            {"$set": {section: value, "metadata.blueprintVersion": next_version, "audit.updatedAt": datetime.now(UTC), "audit.updatedBy": actor_id}},
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            raise BlueprintVersionConflict("Blueprint was modified by another request.")
        self.db[AUDIT_COLLECTION].insert_one({"tenantId": tenant_id, "actorId": actor_id, "action": "blueprint.section.updated", "section": section, "fromVersion": expected_version, "toVersion": next_version, "createdAt": datetime.now(UTC)})
        # Mongo identity is storage metadata, not a JSON Blueprint extension.
        # Keeping ObjectId here raises after the write and prevents legacy/cache sync.
        updated.pop("_id", None)
        return extend_blueprint(BlueprintV2.model_validate(updated))

    def patch_sections(self, *, tenant_id: str, actor_id: str, sections: dict[str, dict[str, Any]], expected_version: int) -> BlueprintV2:
        """Commit related profile sections together under one version check."""
        if not sections or any(section not in ALLOWED_SECTIONS for section in sections):
            raise ValueError('Unsupported Blueprint sections.')
        current = self.get(tenant_id)
        if not current or current.metadata.blueprintVersion != expected_version:
            raise BlueprintVersionConflict('Blueprint version does not match expectedVersion.')
        validated = BlueprintV2.model_validate({**current.model_dump(mode='json'), **sections}).model_dump(mode='json')
        now = datetime.now(UTC)
        self.db[HISTORY_COLLECTION].insert_one({**current.model_dump(mode='json'), 'recordedAt': now, 'recordedBy': actor_id})
        updated = self.db[COLLECTION].find_one_and_update(
            {'tenant.id': tenant_id, 'metadata.blueprintVersion': expected_version},
            {'$set': {**{key: validated[key] for key in sections}, 'metadata.blueprintVersion': expected_version + 1, 'audit.updatedAt': now, 'audit.updatedBy': actor_id}},
            return_document=ReturnDocument.AFTER)
        if not updated:
            raise BlueprintVersionConflict('Blueprint was modified by another request.')
        self.db[AUDIT_COLLECTION].insert_one({'tenantId': tenant_id, 'actorId': actor_id, 'action': 'blueprint.sections.updated', 'sections': list(sections), 'fromVersion': expected_version, 'toVersion': expected_version + 1, 'createdAt': now})
        updated.pop('_id', None)
        return extend_blueprint(BlueprintV2.model_validate(updated))

    def rollback(self, *, tenant_id: str, actor_id: str, expected_version: int, target_version: int) -> BlueprintV2:
        current = self.get(tenant_id)
        if not current:
            raise LookupError("Blueprint V2 not found.")
        if current.metadata.blueprintVersion != expected_version:
            raise BlueprintVersionConflict("Blueprint version does not match expectedVersion.")
        target = self.db[HISTORY_COLLECTION].find_one({"tenant.id": tenant_id, "metadata.blueprintVersion": target_version}, {"_id": 0})
        if not target:
            raise LookupError(f"Blueprint version {target_version} is not available.")
        self.db[HISTORY_COLLECTION].insert_one({**current.model_dump(mode="json"), "recordedAt": datetime.now(UTC), "recordedBy": actor_id})
        target.pop("_id", None)
        target.pop("recordedAt", None)
        target.pop("recordedBy", None)
        target["metadata"]["blueprintVersion"] = expected_version + 1
        target["audit"] = {**target.get("audit", {}), "updatedAt": datetime.now(UTC), "updatedBy": actor_id}
        self.db[COLLECTION].replace_one({"tenant.id": tenant_id, "metadata.blueprintVersion": expected_version}, target)
        self.db[AUDIT_COLLECTION].insert_one({"tenantId": tenant_id, "actorId": actor_id, "action": "blueprint.rolled_back", "targetVersion": target_version, "toVersion": expected_version + 1, "createdAt": datetime.now(UTC)})
        result = extend_blueprint(BlueprintV2.model_validate(target))
        return result


def ensure_blueprint_v2_indexes(database: Any) -> None:
    database[COLLECTION].create_index("tenant.id", unique=True, name="uq_blueprint_v2_tenant")
    database[HISTORY_COLLECTION].create_index([("tenant.id", 1), ("metadata.blueprintVersion", -1)], name="ix_blueprint_history_tenant_version")
    database[AUDIT_COLLECTION].create_index([("tenantId", 1), ("createdAt", -1)], name="ix_business_audit_tenant_time")
    database["business_sequences"].create_index([("tenantId", 1), ("key", 1)], unique=True, name="uq_business_sequence")
    database["cms_page_versions"].create_index([("tenantId", 1), ("pageSlug", 1), ("_id", -1)], name="ix_cms_page_versions")


def allocate_sequence(database: Any, *, tenant_id: str, key: str, start: int = 1) -> int:
    if start != 1:
        raise ValueError("Atomic sequence allocation currently requires start=1.")
    row = database["business_sequences"].find_one_and_update(
        {"tenantId": tenant_id, "key": key},
        {"$inc": {"value": 1}, "$setOnInsert": {"createdAt": datetime.now(UTC)}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return int(row["value"])
