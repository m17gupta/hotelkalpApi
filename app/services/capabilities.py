from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Iterable

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.mongo import get_runtime_mongo_database
from app.repositories import platform as platform_repository
from app.services.blueprint_v2 import BlueprintService
from app.services.errors import NotFoundError, ValidationError


CAPABILITY_CATALOG: tuple[dict[str, Any], ...] = (
    {"code": "ai.connections.byok", "label": "Own AI connections", "group": "ai", "description": "Use explicitly shared or personal provider credentials; requires the inherited BYOK switch.", "defaultEnabled": False, "requires": ["tenant-ai-governance"]},
    {"code": "ai.text.generate", "label": "AI text generation", "group": "ai", "description": "Governed text generation through shared AI routing.", "defaultEnabled": False, "requires": ["tenant-ai-governance"]},
    {"code": "ai.image.generate", "label": "AI image generation", "group": "ai", "description": "Governed image generation through shared AI routing.", "defaultEnabled": False, "requires": ["tenant-ai-governance"]},
    {"code": "ai.video.generate", "label": "AI video generation", "group": "ai", "description": "Reserved capability; no video adapter is available in this release.", "defaultEnabled": False, "requires": ["tenant-ai-governance"]},
    {"code": "growth-studio", "label": "Growth Studio", "group": "growth", "description": "Business social drafts, publishing calendar, connections and keyword planning.", "defaultEnabled": True},
    {"code": "website", "label": "Website", "group": "foundation", "description": "Public website and CMS pages.", "defaultEnabled": True, "required": True},
    {"code": "studio", "label": "KalpStudio", "group": "foundation", "description": "Database-first page and section editing.", "defaultEnabled": True, "required": True},
    {"code": "seo-suite", "label": "SEO Light", "group": "growth", "description": "Essential metadata, indexability, robots, sitemap and page-health visibility.", "defaultEnabled": True, "apiContracts": ["Publishing Page metadata", "Publishing Blueprint", "SEO workspace dashboard"]},
    {"code": "seo-pro", "label": "SEO Pro", "group": "growth", "description": "Complete page intelligence, AI-search readiness, search analytics, business recommendations, monitoring and governed fixes.", "defaultEnabled": False, "requires": ["seo-suite"], "apiContracts": ["SEO workspace dashboard", "SEO governed recommendations", "Publishing Page metadata"]},
    {"code": "tenant-ai-governance", "label": "Governed AI", "group": "foundation", "description": "Business and vertical Knowledge-aware AI assistance.", "defaultEnabled": True},
    {"code": "custom-domain", "label": "Custom domain", "group": "foundation", "description": "Attach a business-owned domain in addition to the Kalp subdomain.", "defaultEnabled": False},
    {"code": "commerce.catalog", "label": "Product catalog", "group": "storefront", "description": "Products, variants, collections and categories.", "defaultEnabled": True, "requires": ["website"]},
    {"code": "commerce.wholesale", "label": "Wholesale pricing", "group": "storefront", "description": "Business-authorized wholesale price choices for approved customers.", "defaultEnabled": False, "requires": ["commerce.catalog"]},
    {"code": "commerce.search", "label": "Catalog search", "group": "storefront", "description": "Search and filter published products.", "defaultEnabled": True, "requires": ["commerce.catalog"]},
    {"code": "commerce.cart", "label": "Cart and order notes", "group": "storefront", "description": "Server-synchronized cart, drawer, notes and shipping estimate entry.", "defaultEnabled": True, "requires": ["commerce.catalog"]},
    {"code": "commerce.inventory", "label": "Inventory", "group": "operations", "description": "Stock control and atomic checkout reservations.", "defaultEnabled": True, "requires": ["commerce.catalog"]},
    {"code": "commerce.coupons", "label": "Coupons", "group": "growth", "description": "Database-backed discounts, targeting and usage limits.", "defaultEnabled": True, "requires": ["commerce.cart"]},
    {"code": "commerce.checkout", "label": "Checkout", "group": "checkout", "description": "Quote, order and payment-intent flow. Public release remains separately certified.", "defaultEnabled": True, "requires": ["commerce.cart"], "releaseGate": "checkout-certification"},
    {"code": "commerce.customer-accounts", "label": "Customer accounts", "group": "customer", "description": "Account, address and customer-owned order surfaces.", "defaultEnabled": False, "requires": ["commerce.checkout"]},
    {"code": "commerce.wishlist", "label": "Wishlist", "group": "customer", "description": "Saved products for authenticated customers.", "defaultEnabled": False, "requires": ["commerce.customer-accounts"]},
    {"code": "commerce.reviews", "label": "Product reviews", "group": "customer", "description": "Moderated product ratings and reviews.", "defaultEnabled": False, "requires": ["commerce.catalog"]},
    {"code": "commerce.payments.razorpay", "label": "Razorpay", "group": "payments", "description": "India-focused payment authorization and webhooks.", "defaultEnabled": False, "recommendedFor": ["IN"], "requires": ["commerce.checkout"], "credentialRequired": True},
    {"code": "commerce.payments.stripe", "label": "Stripe", "group": "payments", "description": "Card and wallet payment authorization and webhooks.", "defaultEnabled": False, "requires": ["commerce.checkout"], "credentialRequired": True},
    {"code": "commerce.payments.paypal", "label": "PayPal", "group": "payments", "description": "PayPal order authorization and webhooks.", "defaultEnabled": False, "requires": ["commerce.checkout"], "credentialRequired": True},
    {"code": "commerce.shipping.local", "label": "Configured shipping zones", "group": "shipping", "description": "Local pickup, delivery and configured zone rates.", "defaultEnabled": True, "requires": ["commerce.checkout"]},
    {"code": "commerce.shipping.ups", "label": "UPS", "group": "shipping", "description": "UPS rates and tracking.", "defaultEnabled": False, "requires": ["commerce.checkout"], "credentialRequired": True},
    {"code": "commerce.shipping.usps", "label": "USPS", "group": "shipping", "description": "Approved USPS contract rates and tracking.", "defaultEnabled": False, "recommendedFor": ["US"], "requires": ["commerce.checkout"], "credentialRequired": True},
    {"code": "commerce.shipping.india-post", "label": "India Post", "group": "shipping", "description": "Approved India Post contract rates and tracking.", "defaultEnabled": False, "recommendedFor": ["IN"], "requires": ["commerce.checkout"], "credentialRequired": True},
)

EXPERIENCE_OPTION_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "key": "notification_bar", "selectionKey": "frontend_notification_bar",
        "label": "Notification bar", "category": "communication", "visibility": "public",
        "placements": ["global-top", "header"], "defaultEnabled": True,
        "description": "A governed announcement for offers, service notices or important updates.",
        "preview": {"kind": "banner", "title": "Important update", "detail": "Short message with one optional action."},
        "skillKeywords": ["content-design", "responsive-ui", "accessibility"],
        "apiContracts": ["Publishing Blueprint", "Publishing Header", "Publishing Page metadata"],
    },
    {
        "key": "support_chat", "selectionKey": "frontend_support_chat",
        "label": "Support chat", "category": "communication", "visibility": "public",
        "placements": ["fixed-launcher", "contact-page"], "defaultEnabled": False,
        "description": "A visible support entry with an explicit human or governed AI handoff.",
        "preview": {"kind": "chat", "title": "How can we help?", "detail": "Conversation entry and response expectation."},
        "skillKeywords": ["conversation-design", "support-operations", "privacy"],
        "apiContracts": ["Business Forms", "KalpBodh governed conversation"],
    },
    {
        "key": "multi_step_forms", "selectionKey": "frontend_multi_step_forms",
        "label": "Multi-step forms", "category": "conversion", "visibility": "public",
        "placements": ["page-section", "modal", "dedicated-flow"], "defaultEnabled": False,
        "description": "Long enquiries or applications split into clear, recoverable steps.",
        "preview": {"kind": "steps", "title": "Tell us what you need", "detail": "Progress, validation and completion state."},
        "skillKeywords": ["form-design", "validation", "conversion-ux"],
        "apiContracts": ["Business Forms", "Form Submissions", "Email notification templates"],
    },
    {
        "key": "page_comments", "selectionKey": "frontend_page_comments",
        "label": "Page review comments", "category": "collaboration", "visibility": "operator",
        "placements": ["page-overlay", "admin-review"], "defaultEnabled": False,
        "description": "Role-governed comments tied to a Page position and review state.",
        "preview": {"kind": "comment", "title": "Review this section", "detail": "Comment, position, status and assignee."},
        "skillKeywords": ["collaboration-design", "rbac", "content-operations"],
        "apiContracts": ["Publishing Page Reviews"],
    },
    {
        "key": "inline_editing", "selectionKey": "frontend_inline_editing",
        "label": "Frontend draft editing", "category": "collaboration", "visibility": "operator",
        "placements": ["inline-page", "admin-review"], "defaultEnabled": False,
        "description": "Authorized operators prepare reviewable field drafts from the live Page context.",
        "preview": {"kind": "editor", "title": "Edit this heading", "detail": "Draft first; review and Publication stay governed."},
        "skillKeywords": ["content-modeling", "draft-workflow", "rbac"],
        "apiContracts": ["Publishing Page Drafts", "Publishing Composition"],
    },
    {
        "key": "site_search", "selectionKey": "frontend_site_search",
        "label": "Website search", "category": "conversion", "visibility": "public",
        "placements": ["header", "search-page", "command-dialog"], "defaultEnabled": False,
        "description": "Search across the selected Business's published Pages and applicable catalogue.",
        "preview": {"kind": "search", "title": "Search this website", "detail": "Published results with type-aware filters."},
        "skillKeywords": ["search-ux", "information-architecture", "seo"],
        "apiContracts": ["Publishing public site", "Commerce Catalog Search", "SEO workspace dashboard"],
    },
)

LEGACY_ALIASES = {
    "hasEcommerce": "commerce.checkout",
    "hasInventory": "commerce.inventory",
    "hasMarketing": "commerce.coupons",
}


def build_capability_inventory(
    *, catalog_items: Iterable[dict[str, Any]], entitled_codes: Iterable[str],
    activated_codes: Iterable[str], blueprint_document: dict[str, Any],
) -> dict[str, Any]:
    """Read-only projection. Unknown configuration, health and use stay unknown."""
    entitled, activated = set(entitled_codes), set(activated_codes)
    commerce_config = (((blueprint_document.get("verticals") or {}).get("commerce") or {}).get("configuration") or {})
    checkout_configured = (commerce_config.get("checkout") or {}).get("enabled")
    catalog_form = (commerce_config.get("catalog") or {}).get("enquiryFormId")
    items = []
    for item in catalog_items:
        code = str(item["code"])
        configured: bool | None = None
        if code == "commerce.checkout" and isinstance(checkout_configured, bool):
            configured = checkout_configured
        elif code == "commerce.catalog" and catalog_form:
            configured = True
        items.append({
            "capabilityCode": code,
            "assigned": True,
            "entitled": code in entitled,
            "activated": code in activated,
            "configured": configured,
            "healthy": None,
            "used": None,
        })
    return {"schemaVersion": "1.0", "items": items,
            "semantics": {"null": "unknown_or_no_authoritative_evidence"}}


def enabled_verticals(value: object) -> frozenset[str]:
    """Canonical stored packs, including legacy string and JSON-list encodings."""
    import json
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (ValueError, TypeError):
            decoded = value
        value = decoded.replace(',', ' ').split() if isinstance(decoded, str) else decoded
    values = value if isinstance(value, (list, tuple, set, frozenset)) else []
    aliases = {
        'ecommerce': 'commerce', 'e-commerce': 'commerce', 'hospitality': 'hotel',
        'cms': 'portfolio', 'website': 'portfolio', 'general': 'portfolio',
    }
    return frozenset(aliases.get(item.strip().lower(), item.strip().lower())
                     for item in values if isinstance(item, str) and item.strip())


def capability_codes(*, vertical: object = "ecommerce") -> set[str]:
    codes = {item["code"] for item in CAPABILITY_CATALOG}
    if "commerce" not in enabled_verticals(vertical):
        return {code for code in codes if not code.startswith("commerce.")}
    return codes


def commerce_mode_codes(values: Iterable[object], mode: str | None) -> list[str]:
    """A mode is a preset of canonical activations, never a separate grant."""
    codes = {str(value) for value in values}
    if mode is None:
        return list(codes)
    if mode not in {'catalogue', 'full'}:
        raise ValidationError('Choose Catalogue only or Full e-commerce.')
    codes.add('commerce.catalog')
    if mode == 'full':
        codes.update({'commerce.cart', 'commerce.checkout'})
    else:
        codes.discard('commerce.cart')
        changed = True
        while changed:
            changed = False
            for item in CAPABILITY_CATALOG:
                if item['code'] in codes and any(parent not in codes for parent in item.get('requires', []) if parent.startswith('commerce.')):
                    codes.remove(item['code'])
                    changed = True
    return list(codes)


def normalize_capability_codes(
    values: Iterable[object],
    *,
    vertical: str = "ecommerce",
    allowed_codes: Iterable[str] | None = None,
) -> list[str]:
    allowed = (
        capability_codes(vertical=vertical)
        if allowed_codes is None
        else capability_codes(vertical="ecommerce").intersection(set(allowed_codes))
    )
    normalized: list[str] = []
    unknown: list[str] = []
    for value in values:
        raw = str(value or "").strip()
        if not raw:
            continue
        code = LEGACY_ALIASES.get(raw, raw)
        # Non-capability legacy module hints remain accepted during migration.
        if code in {"hasBookingEngine", "hasInvoicing", "hasPortfolio"}:
            continue
        if code not in allowed:
            unknown.append(raw)
            continue
        if code not in normalized:
            normalized.append(code)
    if unknown:
        raise ValidationError("Unknown feature code(s): " + ", ".join(sorted(set(unknown))))

    enabled = set(normalized)
    for item in CAPABILITY_CATALOG:
        if item.get("required") and item["code"] in allowed:
            enabled.add(item["code"])
    changed = True
    while changed:
        changed = False
        for item in CAPABILITY_CATALOG:
            if item["code"] not in enabled:
                continue
            for required in item.get("requires", []):
                if required in allowed and required not in enabled:
                    enabled.add(required)
                    changed = True
    return [item["code"] for item in CAPABILITY_CATALOG if item["code"] in enabled]


def inspect_capability_codes(
    values: Iterable[object], *, vertical: str = "ecommerce"
) -> tuple[list[str], list[str]]:
    """Return a usable projection while preserving evidence of legacy values."""
    allowed = capability_codes(vertical=vertical)
    supported: list[str] = []
    unsupported: list[str] = []
    ignored_legacy = {"hasBookingEngine", "hasInvoicing", "hasPortfolio"}
    for value in values:
        raw = str(value or "").strip()
        if not raw:
            continue
        code = LEGACY_ALIASES.get(raw, raw)
        if code in ignored_legacy:
            continue
        if code in allowed:
            supported.append(code)
        elif raw not in unsupported:
            unsupported.append(raw)
    return normalize_capability_codes(supported, vertical=vertical), unsupported


def onboarding_capability_catalog(settings: Settings, *, vertical: str, tenant_slug: str | None = None) -> dict[str, Any]:
    normalized_vertical = "ecommerce" if "commerce" in enabled_verticals(vertical) else "cms"
    items = [dict(item) for item in CAPABILITY_CATALOG if normalized_vertical == "ecommerce" or not item["code"].startswith("commerce.")]
    slug = (tenant_slug or "your-business").strip().lower()
    return {
        "schemaVersion": "1.1.0",
        "vertical": normalized_vertical,
        "capabilities": items,
        "defaultCodes": [item["code"] for item in items if item.get("defaultEnabled") or item.get("required")],
        "experienceOptions": [dict(item) for item in EXPERIENCE_OPTION_CATALOG],
        "hosting": {
            "platformHost": f"{slug}.{settings.website_root_host}",
            "platformUrl": f"https://{slug}.{settings.website_root_host}",
            "localPortRange": [settings.website_app_port_start, settings.website_app_port_end],
            "localUrlPattern": "http://127.0.0.1:{allocatedPort}",
            "provider": settings.website_provider,
        },
        "knowledge": {
            "commonSpaceKey": "standard-ecommerce" if normalized_vertical == "ecommerce" else "standard-cms",
            "businessDocumentKeyPattern": "business.{tenantSlug}.onboarding-profile",
            "automatic": True,
        },
    }


def product_enquiry_form(runtime, tenant_slug, document, form_id):
    """Resolve an existing business-owned Lead / Enquiry form without creating one."""
    from bson import ObjectId
    from app.services.cms_features import preferences
    if not form_id or not preferences(document)['forms']:
        return None
    form = runtime['forms'].find_one({'_id': ObjectId(form_id)}) if ObjectId.is_valid(form_id) else None
    if not form:
        form = runtime['forms'].find_one({'_id': form_id})
    if not form:
        form = runtime['forms'].find_one({'document_key': form_id})
    if form and form.get('tenant_slug') == tenant_slug and (form.get('settings') or {}).get('purpose') == 'lead_enquiry':
        return form
    return None


def update_tenant_capabilities(
    db: Session,
    settings: Settings,
    *,
    tenant_identifier: str,
    codes: Iterable[object],
    actor_id: str,
    approved_codes: frozenset[str] = frozenset(),
    mode: str | None = None,
    expected_version: int | None = None,
    enquiry_form_id: str | None = None,
) -> dict[str, Any]:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_identifier) or platform_repository.get_tenant_by_id(db, tenant_identifier)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_identifier}' was not found.")
    from app.services.capability_policy import BASELINE, APPROVED, validate_capability_update
    if mode is not None and 'commerce' not in enabled_verticals(tenant.vertical_packs):
        raise ValidationError('Commerce modes require an enabled commerce vertical.')
    normalized, policy, account = validate_capability_update(db, tenant, commerce_mode_codes(codes, mode), approved_codes=approved_codes)
    previously_active = set(policy.get("codes") or [])
    # Validate this existing cross-store prerequisite before changing Blueprint.
    from sqlalchemy import select
    from app.db.models import KnowledgeSpaceModel
    if db.scalar(select(KnowledgeSpaceModel.id).where(KnowledgeSpaceModel.key == f'business.{tenant.slug}')) is None:
        from fastapi import HTTPException
        raise HTTPException(409, 'Business Knowledge space was not initialized. No feature settings were changed.')

    runtime = get_runtime_mongo_database(settings, database_name=tenant.mongo_db_name)
    service = BlueprintService(runtime)
    blueprint = service.get(str(tenant.id))
    if blueprint is None:
        raise NotFoundError("Blueprint V2 was not initialized for this tenant.")
    if expected_version is not None and blueprint.metadata.blueprintVersion != expected_version:
        from fastapi import HTTPException
        raise HTTPException(409, 'Business settings changed. Refresh before saving.')
    data = blueprint.model_dump(mode='json')
    saved_form_id = data['verticals']['commerce']['configuration']['catalog'].get('enquiryFormId')
    if enquiry_form_id is not None or mode == 'catalogue':
        selected_form_id = enquiry_form_id or saved_form_id or ''
        form = product_enquiry_form(runtime, tenant.slug, data, selected_form_id)
        if not form:
            raise ValidationError('Choose an enabled Lead / Enquiry form in this business.')
        data['verticals'].setdefault('commerce', {}).setdefault('configuration', {}).setdefault('catalog', {})['enquiryFormId'] = str(form['_id'])
    data['verticals']['commerce']['configuration']['checkout']['enabled'] = 'commerce.checkout' in normalized
    from app.services.blueprint_v2 import BlueprintVersionConflict
    platform = data['platform']
    platform['features'] = {**platform['features'], **{code: code in normalized for code in capability_codes(vertical=tenant.vertical_packs)}}
    try:
        updated = service.patch_sections(tenant_id=str(tenant.id), actor_id=actor_id,
            sections={'platform': platform, 'verticals': data['verticals']}, expected_version=blueprint.metadata.blueprintVersion)
    except BlueprintVersionConflict as exc:
        from fastapi import HTTPException
        raise HTTPException(409, 'Business settings changed. Refresh before saving.') from exc
    # Capture only the already-authorized legacy baseline, never requested codes.
    account.metadata_json = {**(account.metadata_json or {}), BASELINE: policy['legacyCodes'],
                             APPROVED: sorted(set(policy['activationAllowedCodes']) | set(approved_codes))}
    tenant.feature_flags = [*normalized, *policy['unsupportedCodes']]
    db.add(account)
    db.add(tenant)
    from app.services.features.resolver import invalidate_feature_cache
    invalidate_feature_cache(str(tenant.id))
    invalidate_feature_cache(tenant.slug)
    from app.services.knowledge import bootstrap_onboarding_profile
    knowledge_document = bootstrap_onboarding_profile(
        db,
        get_runtime_mongo_database(settings),
        tenant=tenant,
        actor_id=actor_id,
        profile={
            "business": {"name": tenant.display_name, "slug": tenant.slug, "type": tenant.business_type},
            "vertical": tenant.vertical_packs,
            "capabilities": normalized,
            "configuration": {"lastCapabilitySource": "admin.storefront-capabilities"},
        },
    )
    db.commit()
    from app.services.telemetry import TelemetryEnvelope, safely_stage_event, stable_event_id
    for code in sorted(set(normalized).symmetric_difference(previously_active)):
        activated = code in normalized
        event_name = "capability_activated" if activated else "capability_deactivated"
        safely_stage_event(db, TelemetryEnvelope(
            event_id=stable_event_id(event_name, str(tenant.id), f"{code}:{updated.metadata.blueprintVersion}"),
            event_name=event_name,
            occurred_at=datetime.now(UTC),
            environment=settings.env,
            surface="business_api",
            business_id=str(tenant.id),
            stage_code="activated" if activated else "deactivated",
            properties={"capability_code": code, "transition_source": "blueprint_update"},
        ))
    return {
        "tenantSlug": tenant.slug,
        "codes": normalized,
        "blueprintVersion": updated.metadata.blueprintVersion,
        "knowledgeDocumentKey": knowledge_document.document_key,
    }
