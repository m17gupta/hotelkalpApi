"""
services/tenant_provisioning.py
--------------------------------
TenantProvisioningService — takes a clean NewBusinessProfile and provisions
a brand-new, isolated MongoDB database for the new business tenant.

Multi-tenant strategy:
    Each onboarded business gets its own database named:
        <slugified_company_name>_db   e.g. "acme_corp_db"

Collections created:
    - users          ← admin user document (password hashed with bcrypt)
    - brand_settings ← primary_color, accent_color
    - business_info  ← full 3-level taxonomy + company metadata for AI agents
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List
import uuid

import bcrypt
from bson import ObjectId
from bson.errors import InvalidId
from motor.motor_asyncio import AsyncIOMotorClient

from app.modules.ai_dashboard.schemas.onboarding import (
    NewBusinessProfile,
    OnboardingResult,
    OnboardingBusinessInput,
    OnboardingBusinessEnvelope,
    OnboardingBusinessResultSimple,
    MetaDto,
)

logger = logging.getLogger(__name__)

BUSINESS_DEFAULT_AGENTS = [
    {
        "name": "business strategist",
        "display_name": "Business Strategist",
        "role": "Growth planning, offers, and market positioning",
        "color": "#22c55e",
    },
    {
        "name": "sales concierge",
        "display_name": "Sales Concierge",
        "role": "Lead qualification, FAQs, and conversion support",
        "color": "#0ea5e9",
    },
    {
        "name": "operations copilot",
        "display_name": "Operations Copilot",
        "role": "SOP guidance, workflows, and task automation",
        "color": "#f59e0b",
    },
    {
        "name": "content studio",
        "display_name": "Content Studio",
        "role": "Campaign copy, posts, and brand messaging",
        "color": "#a855f7",
    },
]

DEFAULT_BRAND_SETTINGS = {
    "primary_color": "#00f0ff",
    "accent_color": "#8b5cf6",
    "background_color": "#030712",
}

DEFAULT_CURRENCY_BY_COUNTRY = {
    "IN": "INR",
    "US": "USD",
    "AE": "AED",
    "GB": "GBP",
    "EU": "EUR",
}

MODULE_KEY_ALIASES = {
    "publishing": ["website"],
    "content": ["blog", "media", "portfolio"],
    "commerce": ["products", "ecommerce", "invoicing"],
    "kalpai": ["kalpbodh"],
    "operations": ["website"],
}

MODULE_COLLECTION_SEEDS = {
    "website": ["pages", "forms", "form_responses", "marketing_leads"],
    "blog": ["blog_posts", "comments"],
    "branding": ["brand_settings"],
    "products": ["products", "variants", "categories", "attribute_sets"],
    "ecommerce": ["orders", "customers"],
    "invoicing": ["invoices"],
    "media": ["media"],
    "marketing": ["campaigns", "marketing_leads", "coupons"],
    "portfolio": ["portfolio_items"],
    "source": ["sources"],
    "bookings": ["bookings"],
    "hotel_management": ["rooms", "bookings", "hotel_reports"],
    "kalpbodh": ["ai_interactions", "ai_messages"],
    # Legacy aliases kept for backward-compatible seeding.
    "publishing": ["pages", "forms", "form_responses"],
    "content": ["blog_posts", "portfolio_items", "media"],
    "commerce": ["products", "variants", "categories", "orders", "invoices", "customers"],
    "kalpai": ["ai_interactions", "ai_messages"],
    "operations": ["forms", "form_responses"],
}

VALID_PUBLIC_VISIBILITY = {"public", "private"}
VALID_CLAIM_STATUS = {
    "free_unclaimed",
    "claimed_pending",
    "claimed_active",
    "claimed_inactive",
}


def _slugify(name: str) -> str:
    """
    Converts a company name to a safe MongoDB database identifier.
    e.g.  "Acme Corp!"  →  "acme_corp_db"
    """
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower().strip())
    slug = slug.strip("_")
    return f"{slug}_db"


def _safe_string(value: Any) -> str:
    return str(value or "").strip()


def _normalize_string_list(value: Any) -> List[str]:
    if isinstance(value, str):
        raw_items = value.split(",")
    elif isinstance(value, list):
        raw_items = value
    else:
        return []

    output: List[str] = []
    seen: set[str] = set()
    for raw_item in raw_items:
        text = _safe_string(raw_item)
        if not text:
            continue
        if text in seen:
            continue
        seen.add(text)
        output.append(text)
    return output


def _normalize_slug(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_-]+", "-", _safe_string(value).lower())
    normalized = normalized.strip("-_")
    return normalized


def _normalize_domain(value: str) -> str:
    normalized = _safe_string(value).lower()
    if normalized.startswith("http://"):
        normalized = normalized[7:]
    elif normalized.startswith("https://"):
        normalized = normalized[8:]
    normalized = normalized.strip("/")
    return normalized


def _resolve_tenant_key(raw_value: str) -> str:
    candidate = _normalize_slug(raw_value).replace("-", "_")
    return candidate or f"tenant_{uuid.uuid4().hex[:6]}"


def _expand_module_keys(keys: List[str]) -> List[str]:
    expanded: List[str] = []
    seen: set[str] = set()
    for key in _normalize_string_list(keys):
        normalized = _normalize_slug(key)
        alias_targets = MODULE_KEY_ALIASES.get(normalized, [normalized])
        for target in alias_targets:
            if not target or target in seen:
                continue
            seen.add(target)
            expanded.append(target)
    return expanded


def _build_public_profile(
    *,
    tenant_key: str,
    business_name: str,
    primary_domain: str,
    raw_profile: Any,
) -> dict[str, Any]:
    profile = raw_profile if isinstance(raw_profile, dict) else {}

    slug = _normalize_slug(_safe_string(profile.get("slug")) or tenant_key) or tenant_key
    subdomain = _normalize_slug(_safe_string(profile.get("subdomain")) or slug) or slug
    visibility = _safe_string(profile.get("visibility")).lower() or "public"
    if visibility not in VALID_PUBLIC_VISIBILITY:
        visibility = "public"

    claim_status = _safe_string(profile.get("claim_status")).lower() or "free_unclaimed"
    if claim_status not in VALID_CLAIM_STATUS:
        claim_status = "free_unclaimed"

    return {
        "slug": slug,
        "subdomain": subdomain,
        "primary_domain": _normalize_domain(_safe_string(profile.get("primary_domain")) or primary_domain),
        "canonical_domain": _normalize_domain(_safe_string(profile.get("canonical_domain"))),
        "headline": _safe_string(profile.get("headline")) or business_name,
        "summary": _safe_string(profile.get("summary")) or f"{business_name} public profile",
        "visibility": visibility,
        "claim_status": claim_status,
    }


class TenantProvisioningService:
    """
    Provisions an isolated MongoDB database for a newly onboarded business.

    DI usage:
        The router injects the motor client via core.database.get_motor_client().
    """

    def __init__(self, motor_client: AsyncIOMotorClient):
        self._client = motor_client

    @staticmethod
    def _master_db_name() -> str:
        return os.environ.get("MONGODB_DB", "kalpdee_master")

    async def _ensure_unique_tenant_id(self, tenant_id: str) -> str:
        """
        Ensures each onboarding run gets a unique DB name.
        If `acme_corp_db` already exists, we create `acme_corp_2_db`, etc.
        """
        existing = set(await self._client.list_database_names())
        if tenant_id not in existing:
            return tenant_id

        base = tenant_id[:-3] if tenant_id.endswith("_db") else tenant_id
        counter = 2
        while True:
            candidate = f"{base}_{counter}_db"
            if candidate not in existing:
                return candidate
            counter += 1

    async def provision(self, profile: NewBusinessProfile) -> OnboardingResult:
        """
        Full provisioning pipeline:
          1. Generate tenant_id (slugified company name)
          2. Hash admin password with bcrypt
          3. Write users, brand_settings, business_info collections
          4. Return OnboardingResult with full taxonomy for AI agent context
        """
        tenant_id = await self._ensure_unique_tenant_id(_slugify(profile.company_name))
        logger.info("Provisioning tenant: %s → DB: %s", profile.company_name, tenant_id)

        hashed_pw = bcrypt.hashpw(
            profile.admin_password.encode("utf-8"),
            bcrypt.gensalt()
        ).decode("utf-8")

        # MongoDB creates the DB lazily on first write
        tenant_db = self._client[tenant_id]
        now = datetime.now(timezone.utc).isoformat()
        collections_created: List[str] = []

        # ── 1. users collection ──────────────────────────────────────────────
        await tenant_db["users"].insert_one({
            "name": profile.admin_name,
            "email": profile.admin_email,
            "hashed_password": hashed_pw,
            "role": "business_admin",
            "created_at": now,
        })
        collections_created.append("users")

        # ── 2. brand_settings collection ─────────────────────────────────────
        await tenant_db["brand_settings"].insert_one({
            "primary_color": profile.primary_color,
            "accent_color": profile.accent_color,
            "updated_at": now,
        })
        collections_created.append("brand_settings")

        # ── 3. business_info collection ──────────────────────────────────────
        # The full 3-level taxonomy is stored here so Kalpa / Chitra AI agents
        # have deep, specific context when building the business website/app.
        taxonomy: Dict[str, Any] = {
            "industry":         profile.industry,
            "business_type":    profile.business_type,
            "product_category": profile.product_category,
        }
        await tenant_db["business_info"].insert_one({
            "company_name":   profile.company_name,
            "primary_domain": profile.primary_domain,
            "taxonomy":       taxonomy,          # ← 3-level hierarchy for AI
            "status":         "onboarding_complete",
            "onboarded_at":   now,
        })
        collections_created.append("business_info")

        # ── 3b. ai_agent_templates collection ────────────────────────────────
        await tenant_db["ai_agent_templates"].insert_many(
            [
                {
                    **agent,
                    "kind": "default",
                    "created_at": now,
                }
                for agent in BUSINESS_DEFAULT_AGENTS
            ]
        )
        collections_created.append("ai_agent_templates")

        # ── 4. DB-to-DB Cascading Data Clone ──────────────────────────────────
        # Clone Product Attributes, Categories, Products, and Variants
        # from the Master DB to the new Tenant DB, preserving existing ObjectIds
        master_db = self._client[self._master_db_name()]

        bt_id = None
        if profile.business_type:
            try:
                bt_id = ObjectId(profile.business_type)
            except InvalidId:
                pass

        if bt_id:
            logger.info("Cloning master data for business_type ID: %s", bt_id)
            bt_doc = await master_db["business_type"].find_one({"_id": bt_id})

            if bt_doc:
                # 4a. Copy Product Attributes
                attr_ids = bt_doc.get("attributes", [])
                if attr_ids:
                    attr_oids: List[ObjectId] = []
                    for a in attr_ids:
                        try: attr_oids.append(ObjectId(a))
                        except InvalidId: pass
                    
                    attrs_cursor = master_db["product_attributes"].find({"_id": {"$in": attr_oids}})
                    attrs_to_insert = await attrs_cursor.to_list(None)
                    if attrs_to_insert:
                        await tenant_db["product_attributes"].insert_many(attrs_to_insert)
                        collections_created.append("product_attributes")

                # 4b. Copy Product Categories
                pc_cursor = master_db["product_categories"].find({
                    "$or": [
                        {"categoryId": bt_id}, {"categoryId": str(bt_id)},
                        {"parent_id": bt_id}, {"parent_id": str(bt_id)},
                        {"business_type_id": bt_id}, {"business_type_id": str(bt_id)}
                    ]
                })
                pcs_to_insert = await pc_cursor.to_list(None)
                
                pc_oids: List[ObjectId] = []
                pc_strs: List[str] = []
                if pcs_to_insert:
                    await tenant_db["product_categories"].insert_many(pcs_to_insert)
                    collections_created.append("product_categories")
                    for pc in pcs_to_insert:
                        pc_oids.append(pc["_id"])
                        pc_strs.append(str(pc["_id"]))

                # 4c. Copy Products
                if pc_oids or pc_strs:
                    prod_cursor = master_db["products"].find({
                        "$or": [
                            {"categories": {"$in": pc_oids}},
                            {"categories": {"$in": pc_strs}},
                            {"allcategories": {"$in": pc_oids}},
                            {"allcategories": {"$in": pc_strs}}
                        ]
                    })
                    prods_to_insert = await prod_cursor.to_list(None)
                    
                    prod_oids: List[ObjectId] = []
                    if prods_to_insert:
                        await tenant_db["products"].insert_many(prods_to_insert)
                        collections_created.append("products")
                        for p in prods_to_insert:
                            prod_oids.append(p["_id"])

                        # 4d. Copy Product Variants
                        if prod_oids:
                            var_cursor = master_db["product_variants"].find({
                                "productId": {"$in": prod_oids}
                            })
                            vars_to_insert = await var_cursor.to_list(None)
                            if vars_to_insert:
                                await tenant_db["product_variants"].insert_many(vars_to_insert)
                                collections_created.append("product_variants")

        # ── 5. Register onboarding in master DB ─────────────────────────────
        master_record = {
            "tenant_id": tenant_id,
            "company_name": profile.company_name,
            "primary_domain": profile.primary_domain,
            "admin_email": profile.admin_email,
            "taxonomy": taxonomy,
            "brand": {
                "primary_color": profile.primary_color,
                "accent_color": profile.accent_color,
            },
            "status": "onboarding_complete",
            "collections_created": collections_created,
            "created_at": now,
            "updated_at": now,
        }
        inserted = await master_db["onboarded_businesses"].insert_one(master_record)
        master_record_id = str(inserted.inserted_id)

        logger.info(
            "Tenant '%s' provisioned. Taxonomy: %s › %s › %s. Collections: %s",
            tenant_id,
            profile.industry,
            profile.business_type or "—",
            profile.product_category or "—",
            collections_created,
        )

        return OnboardingResult(
            status="provisioned",
            tenant_id=tenant_id,
            admin_email=profile.admin_email,
            master_record_id=master_record_id,
            message=(
                f"Business '{profile.company_name}' has been successfully onboarded. "
                f"Database '{tenant_id}' is ready."
            ),
            collections_created=collections_created,
            taxonomy=taxonomy,   # returned to frontend for display
            business_portal_url="/login",
            business_workspace_url=f"/workspace/{tenant_id}",
        )


    async def provision_business(self, payload: OnboardingBusinessInput, requested_by: str = "system") -> OnboardingBusinessEnvelope:
        """
        Simple, module-based onboarding ported from kalpzero.
        """
        tenant_key = _resolve_tenant_key(payload.tenant_key)
        tenant_id = tenant_key
        master_db = self._client[self._master_db_name()]
        existing = await master_db["onboarded_businesses"].find_one(
            {"$or": [{"tenant_key": tenant_key}, {"tenant_id": tenant_id}]}
        )
        if existing:
            raise ValueError(f"tenant_key '{tenant_key}' already exists.")

        owner_email = _safe_string(payload.owner_email).lower()
        if "@" not in owner_email:
            raise ValueError("owner_email is invalid")

        business_name = _safe_string(payload.business_name) or tenant_key
        owner_display_name = _safe_string(payload.owner_display_name) or "Owner"
        account_type = _safe_string(payload.account_type).lower() or "business"
        provisioning_mode = _safe_string(payload.provisioning_mode).lower() or "full_tenant"
        subscription_level = _safe_string(payload.subscription_level).lower() or "starter"
        industry = _safe_string(payload.industry)
        business_type = _safe_string(payload.business_type)
        product_category = _safe_string(payload.product_category)
        business_contexts = _normalize_string_list(payload.business_contexts)
        enabled_module_keys = _expand_module_keys(payload.enabled_module_keys)
        enabled_feature_keys = _normalize_string_list(payload.enabled_feature_keys)
        enabled_option_keys = _normalize_string_list(payload.enabled_option_keys)
        enabled_plugin_keys = _normalize_string_list(payload.enabled_plugin_keys)

        primary_language = _safe_string(payload.primary_language or payload.language_code).lower() or "en"
        languages = _normalize_string_list(payload.languages) or [primary_language]
        if primary_language not in languages:
            languages.insert(0, primary_language)

        country_code = _safe_string(payload.country_code).upper() or "IN"
        timezone = _safe_string(payload.timezone) or "Asia/Kolkata"
        inferred_currency = DEFAULT_CURRENCY_BY_COUNTRY.get(country_code, "USD")
        primary_currency = _safe_string(payload.primary_currency).upper() or inferred_currency
        currencies = [item.upper() for item in (_normalize_string_list(payload.currencies) or [primary_currency])]
        if primary_currency not in currencies:
            currencies.insert(0, primary_currency)

        raw_brand = payload.brand.model_dump(mode="python") if hasattr(payload.brand, "model_dump") else {}
        brand_settings = {
            "primary_color": _safe_string(raw_brand.get("primary_color")) or DEFAULT_BRAND_SETTINGS["primary_color"],
            "accent_color": _safe_string(raw_brand.get("accent_color")) or DEFAULT_BRAND_SETTINGS["accent_color"],
            "background_color": _safe_string(raw_brand.get("background_color")) or DEFAULT_BRAND_SETTINGS["background_color"],
        }

        primary_domain = _normalize_domain(payload.primary_domain or "")
        raw_public_profile = payload.public_profile.model_dump(mode="python") if hasattr(payload.public_profile, "model_dump") else {}
        public_profile = _build_public_profile(
            tenant_key=tenant_key,
            business_name=business_name,
            primary_domain=primary_domain,
            raw_profile=raw_public_profile,
        )
        primary_domain = public_profile["primary_domain"]

        raw_ai_runtime = payload.ai_runtime.model_dump(mode="python") if hasattr(payload.ai_runtime, "model_dump") else {}
        ai_runtime = {
            "default_model": _safe_string(raw_ai_runtime.get("default_model")) or "gpt-4o-mini",
            "fallback_models": _normalize_string_list(raw_ai_runtime.get("fallback_models")),
            "temperature": float(raw_ai_runtime.get("temperature", 0.4) or 0.4),
            "managed_connector_enabled": bool(raw_ai_runtime.get("managed_connector_enabled", True)),
            "byok_connector_enabled": bool(raw_ai_runtime.get("byok_connector_enabled", False)),
            "agent_validation_records": {},
            "module_agent_assignments": [],
        }

        taxonomy = {
            "industry": industry,
            "business_type": business_type,
            "product_category": product_category,
        }

        settings_blob = {
            "company_name": business_name,
            "primary_domain": primary_domain,
            "account_type": account_type,
            "provisioning_mode": provisioning_mode,
            "subscription_level": subscription_level,
            "industry": industry,
            "business_type": business_type,
            "product_category": product_category,
            "business_contexts": business_contexts,
            "enabled_modules": enabled_module_keys,
            "enabled_features": enabled_feature_keys,
            "enabled_options": enabled_option_keys,
            "enabled_plugins": enabled_plugin_keys,
            "feature_flags": {},
            "languages": languages,
            "primary_language": primary_language,
            "country_code": country_code,
            "timezone": timezone,
            "currencies": currencies,
            "primary_currency": primary_currency,
            "services": {},
            "payments": {},
            "shipping": {},
            "brand": brand_settings,
            "public_profile": public_profile,
            "ai_runtime": ai_runtime,
            "updated_at": None,
            "updated_by": requested_by,
        }

        logger.info("Provisioning business: %s → DB: %s", business_name, tenant_id)

        hashed_pw = bcrypt.hashpw(
            payload.owner_password.encode("utf-8"),
            bcrypt.gensalt()
        ).decode("utf-8")

        tenant_db = self._client[tenant_id]
        now = datetime.now(timezone.utc).isoformat()
        collections_created: List[str] = []

        # ── 1. Create owner user ──────────────────────────────────────────────
        owner_user_id = f"user_{uuid.uuid4().hex[:8]}"
        await tenant_db["users"].insert_one({
            "user_id": owner_user_id,
            "name": owner_display_name,
            "display_name": owner_display_name,
            "email": owner_email,
            "hashed_password": hashed_pw,
            "role": "tenant_owner",
            "created_at": now,
        })
        collections_created.append("users")

        # ── 2. brand_settings ─────────────────────────────────────────────────
        await tenant_db["brand_settings"].insert_one({
            "business_name": business_name,
            "display_name": business_name,
            **brand_settings,
            "updated_at": now,
            "updated_by": requested_by,
        })
        collections_created.append("brand_settings")

        # ── 3. business_info / tenant metadata ────────────────────────────────
        await tenant_db["business_info"].insert_one({
            "tenant_id": tenant_id,
            "tenant_key": tenant_key,
            "company_name": business_name,
            "account_type": account_type,
            "provisioning_mode": provisioning_mode,
            "subscription_level": subscription_level,
            "taxonomy": taxonomy,
            "business_contexts": business_contexts,
            "enabled_module_keys": enabled_module_keys,
            "enabled_feature_keys": enabled_feature_keys,
            "enabled_option_keys": enabled_option_keys,
            "enabled_plugin_keys": enabled_plugin_keys,
            "locale": {
                "language_code": primary_language,
                "languages": languages,
                "country_code": country_code,
                "timezone": timezone,
                "currencies": currencies,
                "primary_currency": primary_currency,
            },
            "primary_domain": primary_domain,
            "public_profile": public_profile,
            "brand": brand_settings,
            "ai_runtime": ai_runtime,
            "settings": settings_blob,
            "status": "onboarding_complete",
            "onboarded_at": now,
            "updated_at": now,
            "updated_by": requested_by,
        })
        collections_created.append("business_info")

        # ── 4. Seed module-specific collections ───────────────────────────────
        if provisioning_mode != "lite_profile":
            for module in enabled_module_keys:
                for collection_name in MODULE_COLLECTION_SEEDS.get(module, []):
                    await tenant_db[collection_name].insert_one({
                        "_seed": True,
                        "module_key": module,
                        "created_at": now
                    })
                    if collection_name not in collections_created:
                        collections_created.append(collection_name)

        # ── 5. Register in master DB ──────────────────────────────────────────
        master_record = {
            "tenant_id": tenant_id,
            "tenant_key": tenant_key,
            "company_name": business_name,
            "admin_email": owner_email,
            "admin_user_id": owner_user_id,
            "account_type": account_type,
            "provisioning_mode": provisioning_mode,
            "subscription_level": subscription_level,
            "taxonomy": taxonomy,
            "business_contexts": business_contexts,
            "business_type": business_type,
            "product_category": product_category,
            "primary_domain": primary_domain,
            "locale": {
                "language_code": primary_language,
                "languages": languages,
                "country_code": country_code,
                "timezone": timezone,
                "currencies": currencies,
                "primary_currency": primary_currency,
            },
            "brand": {
                "primary_color": brand_settings["primary_color"],
                "accent_color": brand_settings["accent_color"],
                "background_color": brand_settings["background_color"],
            },
            "public_profile": public_profile,
            "enabled_module_keys": enabled_module_keys,
            "enabled_feature_keys": enabled_feature_keys,
            "enabled_option_keys": enabled_option_keys,
            "enabled_plugin_keys": enabled_plugin_keys,
            "settings": settings_blob,
            "status": "onboarding_complete",
            "collections_created": collections_created,
            "created_by": requested_by,
            "created_at": now,
            "updated_at": now,
        }
        await master_db["onboarded_businesses"].insert_one(master_record)

        logger.info(
            "Tenant '%s' provisioned simply. Modules: %s. Collections: %s",
            tenant_id,
            enabled_module_keys,
            collections_created,
        )

        return OnboardingBusinessEnvelope(
            data=OnboardingBusinessResultSimple(
                status="created",
                tenant_id=tenant_id,
                tenant_key=tenant_key,
                owner_user_id=owner_user_id,
                workspace_url=f"/workspace/{tenant_id}",
                login_url="/login",
                public_slug=public_profile["slug"],
                enabled_module_keys=enabled_module_keys,
                collections_created=collections_created,
            ),
            meta=MetaDto(
                request_id=str(uuid.uuid4()),
                tenant_id=tenant_id,
                scope_type="system",
                generated_at=now,
            )
        )
