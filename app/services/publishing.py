from app.api.routes import kalp_setting
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.redis import redis_client
from app.db.mongo import RuntimeDocumentStore, get_runtime_mongo_database
from app.repositories import commerce as commerce_repository
from app.repositories import platform as platform_repository
from app.repositories import travel as travel_repository
from app.services.errors import NotFoundError
from app.services.kcp_persistence import KcpPersistenceService
from app.services.kcp_publication import KcpPublicationService
from app.services.platform import get_tenant_or_raise
from typing import Any
import json
import logging

logger = logging.getLogger(__name__)

# V2 blueprint typed models for _default_blueprint_v2
from app.schemas.blueprint_v2 import (
    BlueprintV2,
    BlueprintMetadata,
    TenantConfig,
    BusinessProfile,
    PlatformConfig,
    ExperienceConfig,
    PublicExperienceConfig,
    AdminExperienceConfig,
    LocalizationConfig,
    SeoConfig,
    IntegrationConfig,
    VerticalConfig,
    AiContextConfig,
    CMSBlueprintConfig,
    CMSConfiguration,
    PagePlanItem,
    CommerceBlueprintConfig,
    CommerceConfiguration,
    HotelBlueprintConfig,
    HotelConfiguration,
    ClinicBlueprintConfig,
    ClinicConfiguration,
    ThemeConfig,
)

DEFAULT_PUBLIC_THEME = {
    "mode": "light",
    "tokens": {
        "color": {
            "primary": "#173F35",
            "primary-light": "#2A5C4E",
            "primary-dark": "#0E2721",
            "secondary": "#D96B3B",
            "accent": "#5EDCF2",
            "background": "#F7F1E7",
            "surface": "#FFFDF8",
            "card": "#FFFDF8",
            "text": "#10251E",
            "text-secondary": "#3D5A4E",
            "text-muted": "#66756F",
            "border": "#E6DDD0",
            "border-hover": "#D0C5B5",
            "success": "#137A5B",
            "warning": "#B86B00",
            "danger": "#B42318",
            "info": "#4FA3D9"
        },
        "font": {
            "body": "Inter",
            "heading": "Inter",
            "mono": "JetBrains Mono"
        },
        "fontSize": {
            "xs": "12px",
            "sm": "14px",
            "md": "16px",
            "lg": "18px",
            "xl": "20px",
            "2xl": "24px",
            "3xl": "32px",
            "4xl": "40px",
            "5xl": "48px",
            "6xl": "64px"
        },
        "fontWeight": {
            "light": 300,
            "regular": 400,
            "medium": 500,
            "semibold": 600,
            "bold": 700,
            "extrabold": 800
        },
        "lineHeight": {
            "tight": 1.2,
            "normal": 1.5,
            "relaxed": 1.8
        },
        "space": {
            "0": "0",
            "1": "4px",
            "2": "8px",
            "3": "12px",
            "4": "16px",
            "5": "20px",
            "6": "24px",
            "8": "32px",
            "10": "40px",
            "12": "48px",
            "16": "64px",
            "20": "80px",
            "24": "96px"
        },
        "radius": {
            "none": "0",
            "sm": "4px",
            "md": "8px",
            "lg": "16px",
            "xl": "24px",
            "2xl": "32px",
            "full": "9999px"
        },
        "shadow": {
            "sm": "0 2px 8px rgba(23,63,53,.08)",
            "md": "0 4px 16px rgba(23,63,53,.12)",
            "lg": "0 10px 30px rgba(23,63,53,.15)"
        },
        "layout": {
            "container": "1320px",
            "navbar-height": "80px",
            "section-padding": "100px"
        }
    },
    "components": {
        "button": {
            "height": "48px",
            "paddingX": "24px",
            "radius": "{radius.md}",
            "primary": {
                "bg": "{color.primary}",
                "text": "#ffffff",
                "hover": "{color.primary-light}"
            },
            "secondary": {
                "bg": "{color.secondary}",
                "text": "#ffffff",
                "hover": "#C45F2E"
            }
        },
        "input": {
            "height": "48px",
            "paddingX": "16px",
            "paddingY": "12px",
            "radius": "{radius.md}",
            "background": "{color.surface}",
            "text": "{color.text}",
            "border": "{color.border}",
            "placeholder": "{color.text-muted}",
            "focusBorder": "{color.primary}",
            "focusShadow": "0 0 0 4px rgba(23,63,53,.15)"
        },
        "textarea": {
            "minHeight": "140px"
        },
        "modal": {
            "sm": "360px",
            "md": "500px",
            "lg": "700px"
        }
    }
}

DEFAULT_ADMIN_THEME = {
    "version": "1.0.0",
    "mode": "light",
    "density": "comfortable",
    "direction": "ltr",
    "chrome": "solid",
    "motionProfile": "minimal",
    "tokens": {
        "color": {
            "primary": "#0ea5e9",
            "secondary": "#6366f1",
            "accent": "#16a34a",
            "background": "#f8fafc",
            "surface": "#ffffff",
            "card": "#ffffff",
            "text": "#0f172a",
            "muted": "#64748b",
            "border": "#dbe4f0",
            "ring": "#0ea5e9",
            "success": "#22c55e",
            "warning": "#f59e0b",
            "danger": "#ef4444",
            "sidebarBackground": "#ffffff",
            "sidebarForeground": "#0f172a",
            "sidebarBorder": "#e2e8f0",
            "sidebarAccent": "#f1f5f9"
        },
        "typography": {
            "headingFont": "Inter",
            "bodyFont": "Inter",
            "monoFont": "JetBrains Mono",
            "fontScale": 1,
            "fontSize": {
                "xs": "12px",
                "sm": "14px",
                "base": "16px",
                "lg": "18px",
                "xl": "20px",
                "2xl": "24px",
                "3xl": "30px",
                "4xl": "36px"
            },
            "fontWeight": {
                "regular": 400,
                "medium": 500,
                "semibold": 600,
                "bold": 700
            },
            "lineHeight": {
                "tight": 1.25,
                "normal": 1.5,
                "relaxed": 1.75
            }
        },
        "spacing": {
            "1": "4px",
            "2": "8px",
            "3": "12px",
            "4": "16px",
            "5": "20px",
            "6": "24px",
            "8": "32px",
            "10": "40px",
            "12": "48px",
            "16": "64px",
            "section": 96
        },
        "radius": {
            "none": "0",
            "sm": "6px",
            "md": "8px",
            "lg": "12px",
            "xl": "16px",
            "2xl": "20px",
            "full": "9999px"
        },
        "shadow": {
            "sm": "0 1px 2px rgba(0,0,0,.05)",
            "md": "0 4px 8px rgba(0,0,0,.08)",
            "lg": "0 10px 20px rgba(0,0,0,.12)"
        },
        "layout": {
            "sidebar": "inset",
            "layout": "default",
            "container": "100%",
            "headerHeight": "64px"
        },
        "motion": {
            "enabled": True,
            "reducedMotionSafe": True,
            "profile": "minimal"
        }
    },
    "components": {
        "button": {
            "radius": "{radius.lg}",
            "height": "40px",
            "primary": {
                "background": "{color.primary}",
                "text": "#ffffff",
                "hover": "#0284c7"
            },
            "secondary": {
                "background": "{color.secondary}",
                "text": "#ffffff"
            }
        },
        "input": {
            "height": "40px",
            "radius": "{radius.md}",
            "background": "{color.surface}",
            "text": "{color.text}",
            "border": "{color.border}",
            "focusBorder": "{color.primary}"
        },
        "card": {
            "background": "{color.card}",
            "border": "{color.border}",
            "radius": "{radius.lg}",
            "shadow": "{shadow.sm}"
        },
        "sidebar": {
            "background": "{color.sidebarBackground}",
            "text": "{color.sidebarForeground}",
            "border": "{color.sidebarBorder}",
            "accent": "{color.sidebarAccent}",
            "collapsedWidth": "80px",
            "expandedWidth": "260px"
        },
        "table": {
            "rowHeight": "48px",
            "border": "{color.border}",
            "hover": "#f8fafc"
        },
        "modal": {
            "radius": "{radius.xl}",
            "maxWidth": "720px"
        },
        "badge": {
            "radius": "{radius.full}"
        }
    },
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
        "menuColor": "default"
    },
    "overrides": {},
    "metadata": {
        "updatedAt": "2026-07-10T06:06:37.596328+00:00",
        "updatedBy": "admin@nestcraft.com"
    }
}


BLUEPRINT_COLLECTION = "business_blueprints_v2"
PAGE_COLLECTION = "site_pages"
DISCOVERY_COLLECTION = "discovery_profiles"
HOTEL_PROFILE_COLLECTION = "hotel_property_profiles"
HOTEL_AMENITY_COLLECTION = "hotel_amenity_catalogs"
HOTEL_NEARBY_COLLECTION = "hotel_nearby_places"

def _invalidate_publishing_overview_cache(tenant_slug: str):
    redis_client.delete(f"publishing_overview:{tenant_slug}")

def _invalidate_publishing_public_site_cache(tenant_slug: str):
    pattern = f"publishing_public_site:{tenant_slug}:*"
    batch: list[str] = []
    for key in redis_client.scan_iter(match=pattern, count=200):
        batch.append(key)
        if len(batch) >= 200:
            redis_client.delete(*batch)
            batch.clear()
    if batch:
        redis_client.delete(*batch)

def _invalidate_blueprint_cache(tenant_slug: str):
    redis_client.delete(f"publishing_blueprint:{tenant_slug}")
    _invalidate_publishing_overview_cache(tenant_slug)
    _invalidate_publishing_public_site_cache(tenant_slug)

def _invalidate_publishing_pages_cache(tenant_slug: str, page_slug: str | None = None):
    redis_client.delete(f"publishing_pages:{tenant_slug}:all")
    if page_slug:
        redis_client.delete(f"publishing_page:{tenant_slug}:{page_slug}")
    _invalidate_publishing_overview_cache(tenant_slug)
    _invalidate_publishing_public_site_cache(tenant_slug)

def _invalidate_publishing_discovery_cache(tenant_slug: str):
    redis_client.delete(f"publishing_discovery:{tenant_slug}")
    _invalidate_publishing_overview_cache(tenant_slug)
    _invalidate_publishing_public_site_cache(tenant_slug)

def _tenant_runtime_database(db: Session, *, tenant_id: str):
    tenant = platform_repository.get_tenant_by_id(db, tenant_id)
    if tenant is None or not tenant.mongo_db_name:
        raise NotFoundError(f"Tenant '{tenant_id}' runtime database was not found.")
    return get_runtime_mongo_database(get_settings(), database_name=tenant.mongo_db_name)


def _normalize_runtime_document(document: dict[str, object] | None) -> dict[str, object] | None:
    if document is None:
        return None
    normalized = dict(document)
    identifier = normalized.pop("_id", normalized.get("id"))
    normalized["id"] = str(identifier) if identifier is not None else None
    return normalized


def _travel_runtime_snapshot(db: Session, *, tenant_id: str) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    runtime_db = _tenant_runtime_database(db, tenant_id=tenant_id)
    packages = [
        _normalize_runtime_document(item)
        for item in runtime_db["travel_packages"].find({"status": "active"}).sort("createdAt", -1)
    ]
    departures = [
        _normalize_runtime_document(item)
        for item in runtime_db["travel_departures"].find({"status": "scheduled"}).sort("departure_date", 1)
    ]
    return [item for item in packages if item is not None], [item for item in departures if item is not None]


def _commerce_runtime_snapshot(
    db: Session, *, tenant_id: str
) -> tuple[list[dict[str, object]], dict[str, dict[str, object]], list[dict[str, object]]]:
    runtime_db = _tenant_runtime_database(db, tenant_id=tenant_id)
    products = [
        _normalize_runtime_document(item)
        for item in runtime_db["commerce_products"].find({"status": "active"}).sort("createdAt", -1)
    ]
    products = [item for item in products if item is not None]
    categories = [
        _normalize_runtime_document(item)
        for item in runtime_db["commerce_categories"].find({}).sort("created_at", -1)
    ]
    category_lookup = {
        str(item["id"]): item
        for item in categories
        if item is not None and item.get("id") is not None
    }
    product_ids = [str(item["id"]) for item in products if item.get("id") is not None]
    variants = [
        _normalize_runtime_document(item)
        for item in runtime_db["commerce_variants"].find({"product_id": {"$in": product_ids}}).sort("created_at", 1)
    ] if product_ids else []
    return products, category_lookup, [item for item in variants if item is not None]


def _format_minor_currency(amount_minor: int, currency: str) -> str:
    normalized_currency = currency.upper()
    major_value = amount_minor / 100
    if normalized_currency == "INR":
        return f"INR {major_value:,.2f}"
    return f"{normalized_currency} {major_value:,.2f}"


def _theme_for_vertical(vertical_pack: str, *, admin: bool) -> dict[str, object]:
    """
    Returns the theme configuration for the given vertical.
    Now standardized to return the same premium theme for all vertical packs.
    """
    return {
        "colors": {
            "primary": "#f3f1f1",
            "secondary": "#33335b",
            "accent": "#f0bd14",
            "surface": "#120c0c",
            "background": "#130606",
            "text": "#f5fff5",
            "buttons": {
                "primary": "#ca591c",
                "primaryText": "#ffffff",
                "secondary": "#c41212",
                "secondaryText": "#ffffff",
            },
        },
        "typography": {
            "bodyFont": "Inter",
            "headingFont": "Inter",
            "customFonts": [],
        },
    }

def _default_localization() -> dict[str, object]:
    return {
        "languages": [
            {"code": "en", "label": "English", "is_default": True},
            {"code": "hi", "label": "Hindi", "is_default": False},
        ],
        "timezone": "Asia/Kolkata",
        "currency": "INR",
    }



def _default_vocabulary(vertical_pack: str) -> dict[str, str]:
    vocabulary = {
        "customer": "Customer",
        "order": "Order",
        "booking": "Booking",
        "staff": "Staff",
        "location": "Location",
    }
    if vertical_pack == "hotel":
        vocabulary.update({"customer": "Guest", "booking": "Reservation", "location": "Property"})
    if vertical_pack == "travel":
        vocabulary.update({"booking": "Itinerary", "order": "Trip"})
    if vertical_pack == "commerce":
        vocabulary.update({"order": "Order", "location": "Storefront"})
    return vocabulary


def _default_routes(vertical_pack: str) -> list[dict[str, object]]:
    routes = [
        {"key": "home", "path": "/", "page_slug": "home", "visibility": "public"},
        {"key": "about", "path": "/about", "page_slug": "about", "visibility": "public"},
        {"key": "contact", "path": "/contact", "page_slug": "contact", "visibility": "public"},
    ]
    if vertical_pack == "commerce":
        routes.append({"key": "catalog", "path": "/catalog", "page_slug": "catalog", "visibility": "public"})
    if vertical_pack == "travel":
        routes.append({"key": "packages", "path": "/packages", "page_slug": "packages", "visibility": "public"})
    if vertical_pack == "hotel":
        routes.append({"key": "stay", "path": "/stay", "page_slug": "stay", "visibility": "public"})
    return routes


def _default_dashboard_widgets(vertical_pack: str) -> list[dict[str, object]]:
    widgets = [
        {
            "key": "traffic",
            "title": "Traffic Overview",
            "metric": "Sessions",
            "description": "Track demand, page reach, and conversion intent.",
        },
        {
            "key": "forms",
            "title": "Lead Capture",
            "metric": "Responses",
            "description": "Monitor inquiry and funnel health across forms.",
        },
    ]
    if vertical_pack == "commerce":
        widgets.append(
            {
                "key": "orders",
                "title": "Commerce Ops",
                "metric": "Orders",
                "description": "Observe order throughput and stock impact.",
            }
        )
    if vertical_pack == "travel":
        widgets.append(
            {
                "key": "departures",
                "title": "Trip Pipeline",
                "metric": "Departures",
                "description": "Track departures, quotes, and conversion flow.",
            }
        )
    if vertical_pack == "hotel":
        widgets.append(
            {
                "key": "occupancy",
                "title": "Property Ops",
                "metric": "Occupancy",
                "description": "Surface room status and reservation flow.",
            }
        )
    return widgets


def _default_blueprint(tenant, extra_metadata: dict[str, Any] | None = None) -> dict[str, object]:
    public_theme = _theme_for_vertical("", admin=False)
    admin_theme = _theme_for_vertical("", admin=True)

    enabled_modules = [
        "publishing.pages",
        "publishing.discovery",
        "publishing.blueprints",
    ]
    if tenant.vertical_packs:
        enabled_modules.append(tenant.vertical_packs)

    blueprint = {
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "version": 1,
        "business_label": tenant.display_name,
        "vertical_packs": tenant.vertical_packs,
        "enabled_modules": enabled_modules,
        "businessProfile": {
            "businessInfo": {
                "name": tenant.display_name,
                "industry":    "",
                "legalName":   "",
                "foundedDate": "",
            },
            "communications": {
                "supportEmail": "",
                "salesEmail":   "",
                "pressEmail":   "",
                "primaryEmail": "",
            },
            "contactInfo": {
                "primaryPhone": "",
                "whatsapp":     "",
                "website":      "",
                "workingHours": "",
            },
            "legalRegulatory": {
                "registrationNumber": "",
                "taxId":              "",
            },
        },
        "brandAssets": {
            "admin_theme":  admin_theme,
            "public_theme": public_theme,
            "logo": "",
            "icon": ""
        },
        "brandValue": {
            "values": [],
            "brandTaglines": {
                "primary_slogan": "",
                "secondary_message": "",
                "short_message": "",
            },
            "socialMedia": [], 
        },
       "commerce": {
        "storeConfig": {
            "address": {
                "line1":      "",
                "line2":      "",
                "city":       "",
                "state":      "",
                "postalCode": "",
                "country":    "",
            },
            "taxRegistration": {
                "type":        "GSTIN",   # "GSTIN" | "VAT" | "EIN" | "OTHER"
                "number":      "",
                "legalEntity": "",
            },
            "orderNumber": {
                "prefix":     "ORD-",
                "suffix":     "",
                "padding":    5,
                "nextNumber": 1001,
            },
        },
        "currenciesTaxes": {
            "currency": {
                "baseCurrency": "USD",
            },
            "formatting": {
                "symbolPosition":    "before",   # "before" | "after"
                "thousandsSeparator": ",",        # "," | "." | " "
                "decimalSeparator":   ".",        # "." | ","
                "decimalPlaces":      2,
            },
            "tax": {
                "pricesIncludeTax": False,
                "taxRules": [],
                # each entry: {
                #   "id": str, "label": str, "rate": float,
                #   "region": str, "inclusive": bool, "enabled": bool
                # }
            },
        },
        "paymentProviders": {
            "gateways": [
                {"id": "stripe",   "name": "Stripe",   "enabled": False, "publicKey": "", "testMode": True},
                {"id": "razorpay", "name": "Razorpay", "enabled": False, "publicKey": "", "testMode": True},
                {"id": "paypal",   "name": "PayPal",   "enabled": False, "publicKey": "", "testMode": True},
            ],
            "manualMethods": [{"id": "cod", "label": "Cash on delivery", "enabled": True}, {"id": "cash", "label": "Pay at pickup", "enabled": True}],
            # each entry: { "id": str, "label": str, "instructions": str, "enabled": bool }
        },
        "shippingRegions": {
            "localFulfillment": {
                "localPickup":   True,
                "localDelivery": False,
            },
            "freeShipping": {
                "threshold": 0,
            },
            "zones": [],
            # each entry: {
            #   "id": str, "name": str, "regions": [],
            #   "rateType": "flat" | "weight",
            #   "flatRate": float, "weightRate": float, "enabled": bool
            # }
        },
        "checkoutPolicies": {
            "customerAccounts": {
                "guestCheckout":  True,
                "requireAccount": False,
                "marketingOptIn": False,
            },
            "requiredFields": {
                "requirePhone":   False,
                "requireCompany": False,
            },
            "policies": {
                "refund":   {"label": "Refund / return policy", "url": ""},
                "shipping": {"label": "Shipping policy",        "url": ""},
                "terms":    {"label": "Terms of service",        "url": ""},
                "privacy":  {"label": "Privacy policy",          "url": ""},
            },
        },
        },
        "mediaConfiguration": {
            "selectedProvider": "local",
            "cloudinary": {
                "cloudName": "",
                "apiKey": "",
                "apiSecret": "",
            },
            "s3": {
                "bucketName": "",
                "region": "",
                "accessKeyId": "",
                "secretAccessKey": "",
                "endpoint": "",
            },
        },
        "localization": getattr(tenant, "localization", _default_localization()),
    }

    if extra_metadata:
        for field in [
            "admin_email", "adminPassword", "templates", "toneTags",
            "primaryGoal", "masterPrompt", "agency_slug",
            "business_type", "infra_mode", "mediaConfiguration",
            "businessProfile", "brandAssets", "brandValue", "commerce",
            "localization", "permalinkDetails", "branding", "tags", "jobs",
        ]:
            if field in extra_metadata and extra_metadata[field] is not None:
                blueprint[field] = extra_metadata[field]
        if "business_blueprint" in extra_metadata and extra_metadata["business_blueprint"] is not None:
            blueprint["business_blueprint"] = extra_metadata["business_blueprint"]

    return blueprint


# ── Phase 4 — V2 Blueprint Seeding ──────────────────────────────────

def _cms_page_plan_for_packs(packs: list[str]) -> list[dict[str, Any]]:
    """Return CMS pagePlan entries appropriate for the selected vertical packs."""
    common = [
        {"key": "home", "route": "/", "required": True},
        {"key": "about", "route": "/about", "required": True},
        {"key": "contact", "route": "/contact", "required": True},
        {"key": "privacy-policy", "route": "/privacy-policy", "required": True},
        {"key": "terms", "route": "/terms", "required": True},
        {"key": "cookie-policy", "route": "/cookie-policy", "required": True},
    ]
    if "commerce" in packs:
        common.extend([
            {"key": "shop", "route": "/shop", "required": True},
            {"key": "product", "route": "/products/[slug]", "required": True, "template": True},
            {"key": "shipping-policy", "route": "/shipping-policy", "required": True},
            {"key": "returns-refunds", "route": "/returns-refunds", "required": True},
        ])
    if "hotel" in packs:
        common.extend([
            {"key": "rooms", "route": "/rooms", "required": True},
            {"key": "room-detail", "route": "/rooms/[slug]", "required": True, "template": True},
            {"key": "dining", "route": "/dining", "required": True},
            {"key": "gallery", "route": "/gallery", "required": True},
            {"key": "booking-terms", "route": "/booking-terms", "required": True},
            {"key": "cancellation-policy", "route": "/cancellation-policy", "required": True},
        ])
    if "clinic" in packs:
        common.extend([
            {"key": "services", "route": "/services", "required": True},
            {"key": "service-detail", "route": "/services/[slug]", "required": True, "template": True},
            {"key": "practitioners", "route": "/doctors", "required": True},
            {"key": "appointments", "route": "/appointments", "required": True},
            {"key": "emergency-notice", "route": "/emergency-notice", "required": True},
            {"key": "patient-consent", "route": "/patient-consent", "required": True},
        ])
    return common


def _default_blueprint_v2(
    tenant,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Produce a V2-shaped blueprint document with sensible business defaults.
    The output is a JSON dict that passes BlueprintV2.model_validate().
    """
    meta = extra_metadata or {}
    packs: list[str] = []
    raw_packs = getattr(tenant, "vertical_packs", None)
    if isinstance(raw_packs, list):
        packs = raw_packs
    elif isinstance(raw_packs, str):
        packs = [raw_packs]
    if not packs:
        packs = ["cms"]

    # Ensure CMS is always first
    if "cms" not in packs:
        packs.insert(0, "cms")

    # Determine template ref from packs
    template_suffix = packs[-1] if len(packs) > 1 else "cms"
    template_family = f"kalp-{template_suffix}"

    # Extract business contact info from extra_metadata
    business_profile = meta.get("businessProfile", {}) or {}
    business_info = business_profile.get("businessInfo", {}) if isinstance(business_profile, dict) else {}
    communications = business_profile.get("communications", {}) if isinstance(business_profile, dict) else {}
    contact_info = business_profile.get("contactInfo", {}) if isinstance(business_profile, dict) else {}
    brand_value = meta.get("brandValue", {}) or {}
    brand_assets = meta.get("brandAssets", {}) or {}
    localization = meta.get("localization", {}) or {}
    raw_languages = localization.get("languages")
    if isinstance(raw_languages, dict):
        langs = raw_languages.get("available") or []
        language_default = raw_languages.get("default")
    else:
        langs = raw_languages or [
            {"code": "en", "enabled": True},
            {"code": "hi", "enabled": True},
        ]
        language_default = None
    raw_currencies = localization.get("currencies")
    if isinstance(raw_currencies, dict):
        currencies = raw_currencies.get("available") or []
        currency_default = raw_currencies.get("default")
    else:
        currencies = raw_currencies or [{"code": "INR", "enabled": True}]
        currency_default = None
    default_lang = (
        localization.get("defaultLanguage")
        or localization.get("default_language")
        or language_default
        or "en"
    )
    default_currency = (
        localization.get("defaultCurrency")
        or localization.get("default_currency")
        or currency_default
        or "INR"
    )
    timezone = localization.get("timezone") or getattr(tenant, "timezone", None) or "Asia/Kolkata"
    country = localization.get("country") or "IN"

    # Build verticals
    verticals: dict[str, Any] = {}

    # CMS vertical with pagePlan based on packs
    cms_config = CMSConfiguration(
        pagePlan=[PagePlanItem(**item) for item in _cms_page_plan_for_packs(packs)],
    )
    verticals["cms"] = CMSBlueprintConfig(configuration=cms_config).model_dump(mode="json")

    if "commerce" in packs:
        verticals["commerce"] = CommerceBlueprintConfig(
            configuration=CommerceConfiguration()
        ).model_dump(mode="json")

    if "hotel" in packs:
        verticals["hotel"] = HotelBlueprintConfig(
            configuration=HotelConfiguration()
        ).model_dump(mode="json")

    if "clinic" in packs:
        verticals["clinic"] = ClinicBlueprintConfig(
            configuration=ClinicConfiguration()
        ).model_dump(mode="json")

    raw_modules = meta.get("enabled_modules")
    modules_dict: dict[str, bool] = {}
    if isinstance(raw_modules, dict):
        modules_dict = {str(k): bool(v) for k, v in raw_modules.items()}
    elif isinstance(raw_modules, list):
        modules_dict = {str(m): True for m in raw_modules if m}
    elif isinstance(raw_modules, str):
        modules_dict = {raw_modules: True}

    raw_features = meta.get("enabled_features")
    features_dict: dict[str, bool] = {}
    if isinstance(raw_features, dict):
        features_dict = {str(k): bool(v) for k, v in raw_features.items()}
    elif isinstance(raw_features, list):
        features_dict = {str(code): True for code in raw_features if str(code).strip()}
    elif isinstance(raw_features, str) and raw_features.strip():
        features_dict = {raw_features: True}

    # Build the full BlueprintV2
    bp = BlueprintV2(
        metadata=BlueprintMetadata(migratedFrom=None),
        tenant=TenantConfig(
            id=str(getattr(tenant, "id", "")),
            slug=getattr(tenant, "slug", ""),
            agencySlug=meta.get("agency_slug"),
            deploymentMode=getattr(tenant, "infra_mode", "shared"),
            primaryAdminEmail=meta.get("admin_email"),
        ),
        business=BusinessProfile(
            name=getattr(tenant, "display_name", ""),
            legalName=business_info.get("legalName", ""),
            businessType=meta.get("business_type", ""),
            industry=business_info.get("industry", ""),
            contact={
                "contactInfo": {
                    "primaryPhone": contact_info.get("primaryPhone", ""),
                    "whatsapp": contact_info.get("whatsapp", ""),
                    "website": contact_info.get("website", ""),
                },
                "communications": {
                    "primaryEmail": communications.get("primaryEmail", meta.get("admin_email", "")),
                    "supportEmail": communications.get("supportEmail", ""),
                },
            },
            locations=[
                {
                    "id": "location-primary",
                    "type": "primary",
                    "name": f"{getattr(tenant, 'display_name', '')} Primary",
                    "country": "IN",
                    "region": "",
                    "city": "",
                    "timezone": "Asia/Kolkata",
                    "active": True,
                }
            ],
            legal={"countryOfRegistration": "IN", "privacyContact": ""},
            brand={
                "tagline": "",
                "values": brand_value.get("values", []),
                "tone": [],
                "avoid": [],
                "logoRef": "media://brand/logo-primary",
                "faviconRef": "media://brand/favicon",
            },
        ),
        platform=PlatformConfig(
            packs=packs,
            modules=modules_dict,
            features=features_dict,
        ),
        experience=ExperienceConfig(
            public=PublicExperienceConfig(
                templateRef=f"template://{template_family}/1.0.0",
                navigationProfile=f"{template_suffix}-default",
                theme=ThemeConfig(**DEFAULT_PUBLIC_THEME),
            ),
            admin=AdminExperienceConfig(
                navigationProfile=f"{template_suffix}-manager",
                dashboardWidgets=_widgets_for_pack(packs[-1]) if len(packs) > 1 else ["traffic", "forms"],
                theme=ThemeConfig(**DEFAULT_ADMIN_THEME),
            ),
        ),
        localization=LocalizationConfig(
            defaultLanguage=default_lang,
            languages=langs,
            defaultCurrency=default_currency,
            currencies=currencies,
            timezone=timezone,
            country=country,
        ),
        seo=SeoConfig(
            siteName=getattr(tenant, "display_name", ""),
            titleTemplate=f"%s | {getattr(tenant, 'display_name', 'KalpTree')}",
            canonicalHost=None,
        ),
        integrations=IntegrationConfig(
            media={
                "provider": "cloudinary",
                "enabled": True,
                "mode": "test",
                "credentialRef": f"secret://tenant/{tenant.slug}/media/default"
            },
            email={
                "provider": "smtp",
                "enabled": True,
                "mode": "test",
                "credentialRef": f"secret://tenant/{tenant.slug}/email/transactional"
            },
            payments={
                "provider": "razorpay",
                "enabled": True,
                "mode": "test",
                "credentialRef": f"secret://tenant/{tenant.slug}/payments/razorpay"
            },
            shipping={
                "provider": "shiprocket",
                "enabled": True,
                "mode": "test",
                "credentialRef": f"secret://tenant/{tenant.slug}/shipping/shiprocket"
            }
        ),
        verticals=VerticalConfig(**verticals),
        aiContext=AiContextConfig(
            businessSummary=f"{getattr(tenant, 'display_name', '')} runs on the KalpTree platform.",
            objectives=[],
            constraints=[],
            enabledVerticals=packs,
            allowedDataScopes=[f"{p}.read" for p in packs],
            preferredTerminology={},
            knowledge={
                "commonSpaceRef": f"knowledge://space/standard-{template_suffix}" if len(packs) > 1 else "knowledge://space/standard-cms",
            },
        ),
    )
    return bp.model_dump(mode="json")


def _widgets_for_pack(vertical_pack: str) -> list[str]:
    """Return default dashboard widget keys for the given vertical pack."""
    common = ["traffic", "forms"]
    if vertical_pack == "commerce":
        return common + ["sales-today", "orders-open", "stock-risk", "conversion"]
    if vertical_pack == "hotel":
        return common + ["occupancy", "arrivals", "departures", "room-status"]
    if vertical_pack == "clinic":
        return common + ["appointments-today", "waiting-list", "practitioner-availability"]
    return common + ["release-health"]


def _default_page(tenant, blueprint: dict[str, object], page_slug: str) -> dict[str, object]:
    headline = f"{tenant.display_name} runs on a blueprint-driven digital stack."
    body = (
        "This public experience is composed from theme tokens, route rules, and reusable "
        "React blocks, so each business can look distinct without forking the platform."
    )
    items = [
        {
            "title": "Theme Tokens",
            "description": "Brand, typography, motion, and density rules shape the UI.",
        },
        {
            "title": "Page Schemas",
            "description": "Pages are assembled from composable blocks with SEO-aware metadata.",
        },
        {
            "title": "Common API",
            "description": "Frontend, admin, and future mobile apps share one backend contract.",
        },
    ]
    if page_slug == "catalog":
        headline = f"{tenant.display_name} storefront, without a separate codebase."
        body = "Catalog pages, offers, and interactions are driven by the commerce pack and the blueprint theme."
    elif page_slug == "packages":
        headline = f"{tenant.display_name} destination pages, designed for conversion."
        body = "Travel pages use the same blueprint model while binding to itinerary and departure data."
    elif page_slug == "stay":
        headline = f"{tenant.display_name} booking pages, styled for hospitality."
        body = "Property discovery and reservations can live on the same tenant-branded public runtime."
    elif page_slug == "about":
        headline = f"Why {tenant.display_name} can change design without changing architecture."
        body = "Business blueprints separate design, vocabulary, navigation, and workflow exposure from the platform core."
    elif page_slug == "contact":
        headline = f"Give {tenant.display_name} a channel for inquiries and onboarding."
        body = "Forms, lead capture, and CTA flows can be themed while still landing in one common backend."

    return {
        "tenant_slug": tenant.slug,
        "page_slug": page_slug,
        "route_path": "/" if page_slug == "home" else f"/{page_slug}",
        "title": f"{tenant.display_name} {page_slug.replace('-', ' ').title()}",
        "status": "live" if page_slug == "home" else "preview",
        "seo_title": f"{tenant.display_name} | {page_slug.replace('-', ' ').title()}",
        "seo_description": body,
        "layout": "catalog" if page_slug in {"catalog", "packages", "stay"} else "landing",
        "blocks": [
            {
                "id": "hero-main",
                "kind": "hero",
                "eyebrow": blueprint.get("business_label", ""),
                "headline": headline,
                "body": body,
                "cta_label": "Open Admin",
                "cta_href": "/admin",
                "items": [],
            },
            {
                "id": "feature-core",
                "kind": "feature_grid",
                "headline": "Flexibility without fragmentation",
                "body": "The same blueprint governs design, route exposure, and module access.",
                "items": items,
            },
            {
                "id": "stats-strip",
                "kind": "stat_strip",
                "headline": "Blueprint Signals",
                "items": [
                    {"title": "Vertical Pack", "value": tenant.vertical_packs or "None"},
                    {"title": "Routes", "value": str(len(blueprint.get("routes", [])))},
                    {"title": "Widgets", "value": str(len(blueprint.get("dashboard_widgets", [])))},
                ],
            },
            {
                "id": "cta-main",
                "kind": "cta",
                "headline": "Extend to web, admin, and mobile from the same rules.",
                "body": "The blueprint is the contract between design freedom and platform control.",
                "cta_label": "Plan Native App",
                "cta_href": "/mobile",
            },
        ],
    }


def _default_discovery(tenant, blueprint: dict[str, object]) -> dict[str, object]:
    cards = []
    for route in blueprint.get("routes", []):
        if route["visibility"] == "public":
            cards.append(
                {
                    "title": route["key"].replace("_", " ").title(),
                    "summary": f"Public route {route['path']} derived from the tenant blueprint.",
                    "href": route["path"],
                    "tags": [tenant.vertical_packs] if tenant.vertical_packs else [],
                }
            )
    return {
        "tenant_slug": tenant.slug,
        "headline": f"{tenant.display_name} is discoverable through a canonical public runtime.",
        "summary": "Discovery cards are materialized from runtime docs so Kalp controls SEO and public routing centrally.",
        "tags": [tenant.vertical_packs] if tenant.vertical_packs else [],
        "cards": cards,
    }


def _store_default_documents(store: RuntimeDocumentStore, tenant, blueprint: dict[str, object]) -> None:
    db_name = tenant.mongo_db_name
    settings = getattr(store, "settings", None)
    if settings is not None:
        from app.services.blueprint_v2 import migrate_v1_to_v2
        v2_doc = migrate_v1_to_v2({"payload": blueprint}, tenant_id=str(tenant.id), tenant_slug=tenant.slug).blueprint.model_dump(mode="json")
        get_runtime_mongo_database(settings, database_name=db_name)[BLUEPRINT_COLLECTION].replace_one({"tenant.id": str(tenant.id)}, v2_doc, upsert=True)
    else:
        store.upsert_document(
            collection=BLUEPRINT_COLLECTION,
            tenant_slug=tenant.slug,
            document_key="blueprint",
            payload=blueprint,
            database_name=db_name
        )
    store.upsert_document(
        collection=DISCOVERY_COLLECTION,
        tenant_slug=tenant.slug,
        document_key="discovery",
        payload=_default_discovery(tenant, blueprint),
        database_name=db_name
    )


def bootstrap_tenant_runtime_documents(
    store: RuntimeDocumentStore, tenant, extra_metadata: dict[str, Any] | None = None
) -> dict[str, object]:
    db_name = tenant.mongo_db_name
    blueprint_document = store.get_document(
        collection=BLUEPRINT_COLLECTION,
        tenant_slug=tenant.slug,
        document_key="blueprint",
        database_name=db_name
    )

    blueprint = (
        blueprint_document["payload"]
        if blueprint_document is not None
        else _default_blueprint(tenant, extra_metadata=extra_metadata)
    )

    seeded_documents: list[dict[str, str]] = []

    settings = getattr(store, "settings", None)
    if settings is not None:
        from app.services.blueprint_v2 import migrate_v1_to_v2

        # Bootstrap creates the canonical document once. A legacy wrapper in
        # the V2 collection is not authority to import or overwrite a profile.
        canonical = migrate_v1_to_v2(
            {"payload": _default_blueprint(tenant, extra_metadata=extra_metadata)},
            tenant_id=str(tenant.id), tenant_slug=tenant.slug,
        ).blueprint.model_dump(mode="json")
        get_runtime_mongo_database(settings, database_name=db_name)[BLUEPRINT_COLLECTION].update_one(
            {"tenant.id": str(tenant.id)}, {"$setOnInsert": canonical}, upsert=True,
        )
    else:
        store.upsert_document(
            collection=BLUEPRINT_COLLECTION,
            tenant_slug=tenant.slug,
            document_key="blueprint",
            payload=blueprint,
            database_name=db_name,
        )

    seeded_documents.append({"collection": BLUEPRINT_COLLECTION, "document_key": "blueprint"})

    store.upsert_document(
        collection=DISCOVERY_COLLECTION,
        tenant_slug=tenant.slug,
        document_key="discovery",
        payload=_default_discovery(tenant, blueprint),
        database_name=db_name
    )

    seeded_documents.append({"collection": DISCOVERY_COLLECTION, "document_key": "discovery"})

    return {
        "seeded_documents": seeded_documents,
        "seeded_document_count": len(seeded_documents),
        "page_slugs": [route["page_slug"] for route in blueprint.get("routes", [])],
    }


def summarize_tenant_runtime_documents(store: RuntimeDocumentStore, *, tenant_slug: str, database_name: str | None = None) -> dict[str, object]:
    seeded_documents: list[dict[str, str]] = []
    blueprint_document = store.get_document(
        collection=BLUEPRINT_COLLECTION,
        tenant_slug=tenant_slug,
        document_key="blueprint",
        database_name=database_name
    )
    
    if blueprint_document is not None:
        seeded_documents.append({"collection": BLUEPRINT_COLLECTION, "document_key": "blueprint"})

    page_documents = sorted(
        store.list_documents(collection=PAGE_COLLECTION, tenant_slug=tenant_slug, database_name=database_name),
        key=lambda item: str(item["document_key"]),
    )
    for document in page_documents:
        seeded_documents.append({"collection": PAGE_COLLECTION, "document_key": str(document["document_key"])})

    discovery_document = store.get_document(
        collection=DISCOVERY_COLLECTION,
        tenant_slug=tenant_slug,
        document_key="discovery",
        database_name=database_name
    )
    if discovery_document is not None:
        seeded_documents.append({"collection": DISCOVERY_COLLECTION, "document_key": "discovery"})

    summary: dict[str, object] = {
        "seeded_documents": seeded_documents,
        "seeded_document_count": len(seeded_documents),
        "page_slugs": [str(document["document_key"]) for document in page_documents],
    }
    settings = getattr(store, "settings", None)
    if settings is not None and database_name:
        state = get_runtime_mongo_database(settings, database_name=database_name)["website_workspace_state"].find_one(
            {"documentKey": "website-workspace"}, {"_id": 0, "createdAt": 0}
        )
        if state:
            state.pop("_id", None)
            updated_at = state.get("updatedAt")
            if isinstance(updated_at, datetime):
                state["updatedAt"] = updated_at.isoformat()
            summary["website_workspace"] = state
    return summary


def _ensure_seeded(db: Session, store: RuntimeDocumentStore, tenant_slug: str):
    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)
    db_name = tenant.mongo_db_name
    settings = getattr(store, "settings", None)
    if settings is not None:
        from app.services.blueprint_v2 import BlueprintService, serialize_v2_as_v1

        canonical = BlueprintService(
            get_runtime_mongo_database(settings, database_name=db_name)
        ).get(str(tenant.id))
        if canonical is None:
            raise NotFoundError("The business canonical publishing profile is not initialized.")
        # Compatibility is a read projection, never a second stored profile or
        # permission to bootstrap/overwrite business state during a GET.
        return tenant, serialize_v2_as_v1(canonical)["payload"]
    blueprint_doc = store.get_document(
        collection=BLUEPRINT_COLLECTION,
        tenant_slug=tenant.slug,
        document_key="blueprint",
        database_name=db_name
    )
    if blueprint_doc is None:
        blueprint = _default_blueprint(tenant)
        _store_default_documents(store, tenant, blueprint)
        blueprint_doc = store.get_document(
            collection=BLUEPRINT_COLLECTION,
            tenant_slug=tenant.slug,
            document_key="blueprint",
            database_name=db_name
        )
    if blueprint_doc is None:
        raise RuntimeError("Runtime publishing documents were not initialized.")
    return tenant, blueprint_doc["payload"]


def _travel_package_items(db: Session, *, tenant_id: str) -> list[dict[str, object]]:
    packages, departures = _travel_runtime_snapshot(db, tenant_id=tenant_id)
    departures_by_package: dict[str, int] = {}
    for departure in departures:
        package_id = str(departure.get("package_id"))
        departures_by_package[package_id] = departures_by_package.get(package_id, 0) + 1

    items: list[dict[str, object]] = []
    for package in packages[:6]:
        items.append(
            {
                "title": str(package["title"]),
                "description": (
                    f"{package['destination_city']}, {package['destination_country']} · "
                    f"{package['duration_days']} days · {departures_by_package.get(str(package['id']), 0)} scheduled departures"
                ),
                "value": f"{package['currency']} {int(package['base_price_minor']):,}",
            }
        )
    return items


def _commerce_catalog_snapshot(
    db: Session, *, tenant_id: str
) -> tuple[list[dict[str, object]], dict[str, dict[str, object]], list[dict[str, object]]]:
    return _commerce_runtime_snapshot(db, tenant_id=tenant_id)


def _commerce_category_items(
    products: list[dict[str, object]], category_lookup: dict[str, dict[str, object]]
) -> list[dict[str, object]]:
    counts_by_category: dict[str, int] = {}
    for product in products:
        for category_id in product.get("category_ids", []):
            normalized_category_id = str(category_id)
            counts_by_category[normalized_category_id] = counts_by_category.get(normalized_category_id, 0) + 1

    items: list[dict[str, object]] = []
    for category_id, count in sorted(counts_by_category.items(), key=lambda item: (-item[1], item[0]))[:6]:
        category = category_lookup.get(category_id)
        if category is None:
            continue
        items.append(
            {
                "title": str(category["name"]),
                "description": str(category.get("description") or "Commerce catalog category"),
                "value": f"{count} active products",
                "href": "/catalog",
            }
        )
    return items


def _commerce_product_items(
    products: list[dict[str, object]],
    variants: list[dict[str, object]],
    category_lookup: dict[str, dict[str, object]],
) -> list[dict[str, object]]:
    variants_by_product: dict[str, list[dict[str, object]]] = {}
    for variant in variants:
        variants_by_product.setdefault(str(variant["product_id"]), []).append(variant)

    items: list[dict[str, object]] = []
    for product in products[:8]:
        product_variants = variants_by_product.get(str(product["id"]), [])
        if product_variants:
            min_price = min(int(variant["price_minor"]) for variant in product_variants)
            max_price = max(int(variant["price_minor"]) for variant in product_variants)
            currency = str(product_variants[0]["currency"])
            if min_price == max_price:
                price_label = _format_minor_currency(min_price, currency)
            else:
                price_label = f"{_format_minor_currency(min_price, currency)} to {_format_minor_currency(max_price, currency)}"
        else:
            price_label = "Price on request"

        category_names = [
            str(category_lookup[str(category_id)]["name"])
            for category_id in product.get("category_ids", [])
            if str(category_id) in category_lookup
        ]
        items.append(
            {
                "title": str(product["name"]),
                "description": (
                    str(product.get("description") or "")
                    or ", ".join(category_names)
                    or "Live product synchronized from the commerce catalog."
                ),
                "value": price_label,
                "href": f"/catalog/{product['slug']}",
            }
        )
    return items


def _commerce_dynamic_page(
    db: Session,
    *,
    tenant,
    blueprint: dict[str, object],
    page_slug: str,
    base_page: dict[str, object],
) -> dict[str, object] | None:
    products, category_lookup, variants = _commerce_catalog_snapshot(db, tenant_id=str(tenant.id))
    logger.debug("Loaded commerce snapshot: products=%d categories=%d", len(products), len(category_lookup))

    if page_slug == "catalog":
        category_items = _commerce_category_items(products, category_lookup)
        product_items = _commerce_product_items(products, variants, category_lookup)
        dynamic_blocks: list[dict[str, object]] = []
        if category_items:
            dynamic_blocks.append(
                {
                    "id": "commerce-live-categories",
                    "kind": "feature_grid",
                    "eyebrow": "Catalog taxonomy",
                    "headline": "Shop by category",
                    "body": "These category summaries are materialized from the canonical commerce catalog.",
                    "items": category_items,
                }
            )
        if product_items:
            dynamic_blocks.append(
                {
                    "id": "commerce-live-products",
                    "kind": "feature_grid",
                    "eyebrow": "Live catalog",
                    "headline": "Products from the commerce runtime",
                    "body": "The storefront is fed from the shared commerce pack, not hardcoded page content.",
                    "items": product_items,
                }
            )
        if not dynamic_blocks:
            return None
        return {**base_page, "blocks": [*base_page["blocks"], *dynamic_blocks]}

    if not page_slug.startswith("catalog/"):
        return None

    product_slug = page_slug.split("/", 1)[1].strip().lower()
    if not product_slug:
        return None
    runtime_db = _tenant_runtime_database(db, tenant_id=str(tenant.id))
    product = _normalize_runtime_document(
        runtime_db["commerce_products"].find_one({"slug": product_slug, "status": "active"})
    )
    if product is None:
        return None
    product_variants = [item for item in variants if item["product_id"] == product["id"]]
    category_names = [
        str(category_lookup[str(category_id)]["name"])
        for category_id in product.get("category_ids", [])
        if str(category_id) in category_lookup
    ]
    primary_currency = str(product_variants[0]["currency"]) if product_variants else "INR"
    if product_variants:
        min_price = min(int(item["price_minor"]) for item in product_variants)
        max_price = max(int(item["price_minor"]) for item in product_variants)
        if min_price == max_price:
            price_label = _format_minor_currency(min_price, primary_currency)
        else:
            price_label = f"{_format_minor_currency(min_price, primary_currency)} to {_format_minor_currency(max_price, primary_currency)}"
    else:
        price_label = "Price on request"

    variant_items = [
        {
            "title": str(variant["label"]),
            "description": f"SKU {variant['sku']}",
            "value": _format_minor_currency(int(variant["price_minor"]), str(variant["currency"])),
        }
        for variant in product_variants[:6]
    ]
    detail_page = {
        "id": f"{tenant.slug}:{page_slug}",
        "tenant_slug": tenant.slug,
        "page_slug": page_slug,
        "route_path": f"/{page_slug}",
        "title": str(product["name"]),
        "status": "live",
        "seo_title": str(product.get("seo_title") or product["name"]),
        "seo_description": str(
            product.get("seo_description") or product.get("description") or f"{product['name']} on {tenant.display_name}"
        ),
        "layout": "catalog",
        "blocks": [
            {
                "id": "commerce-product-hero",
                "kind": "hero",
                "eyebrow": category_names[0] if category_names else blueprint.get("business_label", ""),
                "headline": str(product["name"]),
                "body": str(product.get("description") or "Product detail materialized from the commerce runtime."),
                "cta_label": "Back to Catalog",
                "cta_href": "/catalog",
                "items": [],
            },
            {
                "id": "commerce-product-stats",
                "kind": "stat_strip",
                "headline": "Product Snapshot",
                "items": [
                    {"title": "Price", "value": price_label},
                    {"title": "Variants", "value": str(len(product_variants) or 1)},
                    {"title": "Categories", "value": str(len(category_names) or 1)},
                ],
            },
            {
                "id": "commerce-product-variants",
                "kind": "feature_grid",
                "headline": "Available variants",
                "body": "Variant pricing and SKU structure are served from the commerce pack.",
                "items": variant_items
                or [
                    {
                        "title": "Catalog item",
                        "description": "This product does not currently expose multiple variants.",
                        "value": price_label,
                    }
                ],
            },
        ],
    }
    return detail_page


def _commerce_discovery_cards(db: Session, *, tenant_id: str) -> list[dict[str, object]]:
    products, category_lookup, variants = _commerce_catalog_snapshot(db, tenant_id=tenant_id)
    product_items = _commerce_product_items(products, variants, category_lookup)
    return [
        {
            "title": item["title"],
            "summary": f"{item.get('value', '')} · {item.get('description', '')}".strip(" ·"),
            "href": str(item["href"]),
            "tags": ["commerce", "catalog"],
        }
        for item in product_items[:6]
    ]


def _travel_dynamic_blocks(db: Session, *, tenant_id: str, page_slug: str) -> list[dict[str, object]]:
    if page_slug != "packages":
        return []

    package_items = _travel_package_items(db, tenant_id=str(tenant_id))
    logger.debug("Loaded travel packages: count=%d", len(package_items))
    if not package_items:
        return []

    return [
        {
            "id": "travel-live-packages",
            "kind": "feature_grid",
            "eyebrow": "Live inventory",
            "headline": "Packages from the canonical travel runtime",
            "body": "These package summaries are materialized from the transactional travel pack, not hardcoded page content.",
            "cta_label": None,
            "cta_href": None,
            "items": package_items,
        }
    ]


def _travel_discovery_cards(db: Session, *, tenant_id: str) -> list[dict[str, object]]:
    cards: list[dict[str, object]] = []
    packages, _ = _travel_runtime_snapshot(db, tenant_id=tenant_id)
    for package in packages[:6]:
        cards.append(
            {
                "title": str(package["title"]),
                "summary": (
                    f"{package['destination_city']}, {package['destination_country']} · "
                    f"{package['duration_days']} days from {package['currency']} {int(package['base_price_minor']):,}"
                ),
                "href": "/packages",
                "tags": ["travel", str(package["destination_city"]).lower().replace(" ", "-")],
            }
        )
    return cards


def _hotel_dynamic_blocks(
    store: RuntimeDocumentStore,
    *,
    tenant_slug: str,
    page_slug: str,
    database_name: str | None = None,
) -> list[dict[str, object]]:
    if page_slug != "stay":
        return []

    profiles = [item["payload"] for item in store.list_documents(collection=HOTEL_PROFILE_COLLECTION, tenant_slug=tenant_slug, database_name=database_name)]
    amenity_catalogs = {
        item["payload"]["property_id"]: item["payload"]
        for item in store.list_documents(collection=HOTEL_AMENITY_COLLECTION, tenant_slug=tenant_slug, database_name=database_name)
    }
    nearby_catalogs = {
        item["payload"]["property_id"]: item["payload"]
        for item in store.list_documents(collection=HOTEL_NEARBY_COLLECTION, tenant_slug=tenant_slug, database_name=database_name)
    }
    if not profiles:
        return []

    primary_profile = profiles[0]
    amenity_catalog = amenity_catalogs.get(primary_profile["property_id"], {"categories": []})
    nearby_catalog = nearby_catalogs.get(primary_profile["property_id"], {"places": []})

    amenity_items = []
    for category in amenity_catalog.get("categories", [])[:4]:
        amenity_items.append(
            {
                "title": category["label"],
                "description": ", ".join(item["label"] for item in category.get("amenities", [])[:4]) or "Configured in the hotel catalog.",
            }
        )

    nearby_items = [
        {
            "title": place["name"],
            "description": f"{place['kind']} · {place['distance_km']} km · {place['travel_minutes']} mins",
        }
        for place in nearby_catalog.get("places", [])[:4]
    ]

    blocks = [
        {
            "id": "hotel-profile",
            "kind": "rich_text",
            "headline": primary_profile.get("hero_title") or primary_profile["brand_name"],
            "body": primary_profile.get("description") or primary_profile.get("hero_summary") or "",
            "items": [],
        }
    ]
    if amenity_items:
        blocks.append(
            {
                "id": "hotel-amenities",
                "kind": "feature_grid",
                "headline": "Amenities",
                "body": "Amenity presentation is materialized from the hotel content catalog.",
                "items": amenity_items,
            }
        )
    if nearby_items:
        blocks.append(
            {
                "id": "hotel-nearby",
                "kind": "feature_grid",
                "headline": "Nearby",
                "body": "Help guests understand the local context before they book.",
                "items": nearby_items,
            }
        )
    return blocks


def _hotel_discovery_cards(
    store: RuntimeDocumentStore,
    *,
    tenant_slug: str,
    database_name: str | None = None,
) -> list[dict[str, object]]:
    profiles = [item["payload"] for item in store.list_documents(collection=HOTEL_PROFILE_COLLECTION, tenant_slug=tenant_slug, database_name=database_name)]
    nearby_catalogs = {
        item["payload"]["property_id"]: item["payload"]
        for item in store.list_documents(collection=HOTEL_NEARBY_COLLECTION, tenant_slug=tenant_slug, database_name=database_name)
    }
    cards: list[dict[str, object]] = []
    for profile in profiles[:6]:
        nearby_count = len(nearby_catalogs.get(profile["property_id"], {}).get("places", []))
        cards.append(
            {
                "title": profile.get("brand_name", "Property"),
                "summary": (
                    f"{profile.get('city', '')}, {profile.get('country', '')} · "
                    f"{profile.get('star_rating') or 'Boutique'} star · {nearby_count} nearby highlights"
                ),
                "href": "/stay",
                "tags": ["hotel", "stay"],
            }
        )
    return cards


def get_blueprint(db: Session, store: RuntimeDocumentStore, *, tenant_slug: str) -> dict[str, object]:
    tenant, blueprint = _ensure_seeded(db, store, tenant_slug)
    from fastapi.encoders import jsonable_encoder
    return jsonable_encoder(blueprint)


def update_blueprint(
    db: Session,
    store: RuntimeDocumentStore,
    *,
    tenant_slug: str,
    actor_user_id: str,
    payload: dict[str, object],
) -> dict[str, object]:
    tenant, blueprint = _ensure_seeded(db, store, tenant_slug)
    db_name = tenant.mongo_db_name
    normalized_payload = dict(payload)
    brand_assets = dict(blueprint.get("brandAssets") or {})
    for theme_key in ("public_theme", "admin_theme"):
        if theme_key in normalized_payload:
            brand_assets[theme_key] = normalized_payload.pop(theme_key)
    next_payload = {
        **blueprint,
        **normalized_payload,
        "brandAssets": brand_assets,
        "tenant_id": str(tenant.id),
        "tenant_slug": tenant.slug,
        "version": int(blueprint.get("version", 0)) + 1,
        "updated_at": datetime.now(tz=UTC).isoformat(),
    }
    # These fields are intentionally excluded from persistence
    for _excluded in ("dashboard_widgets", "vocabulary", "mobile_capabilities"):
        next_payload.pop(_excluded, None)
    store.upsert_document(
        collection=BLUEPRINT_COLLECTION,
        tenant_slug=tenant.slug,
        document_key="blueprint",
        payload=next_payload,
        database_name=db_name
    )
    platform_repository.create_audit_event(
        db,
        tenant_id=str(tenant.id),
        actor_user_id=actor_user_id,
        action="publishing.blueprint.updated",
        subject_type="business_blueprint",
        subject_id=tenant.slug,
        metadata_json={"version": next_payload["version"]},
    )
    db.commit()
    _invalidate_blueprint_cache(tenant.slug)
    return next_payload


def list_pages(db: Session, store: RuntimeDocumentStore, *, tenant_slug: str) -> list[dict[str, object]]:
    tenant, _ = _ensure_seeded(db, store, tenant_slug)
    db_name = tenant.mongo_db_name
    documents = store.list_documents(collection=PAGE_COLLECTION, tenant_slug=tenant.slug, database_name=db_name)
    runtime_database = get_runtime_mongo_database(get_settings(), database_name=db_name)
    return [_project_page_head(runtime_database, str(tenant.id), document, prefer_published=False) for document in sorted(documents, key=lambda item: str(item["document_key"]))]


def get_page(
    db: Session,
    store: RuntimeDocumentStore,
    *,
    tenant_slug: str,
    page_slug: str,
) -> dict[str, object]:
    tenant, blueprint = _ensure_seeded(db, store, tenant_slug)
    db_name = tenant.mongo_db_name
    document = store.get_document(collection=PAGE_COLLECTION, tenant_slug=tenant.slug, document_key=page_slug, database_name=db_name)
    if document is None:
        page = _default_page(tenant, blueprint, page_slug)
        if "/" not in page_slug:
            store.upsert_document(
                collection=PAGE_COLLECTION,
                tenant_slug=tenant.slug,
                document_key=page_slug,
                payload=page,
                database_name=db_name
            )
        return page
    
    runtime_database = get_runtime_mongo_database(get_settings(), database_name=db_name)
    return _project_page_head(runtime_database, str(tenant.id), document, prefer_published=True)


def _project_page_head(database, tenant_id: str, document: dict[str, object], *, prefer_published: bool) -> dict[str, object]:
    """Resolve a Page projection without duplicating immutable payloads in the head."""
    pointer = document.get("publishedRevisionId") if prefer_published else document.get("currentRevisionId")
    if not pointer and not prefer_published:
        pointer = document.get("publishedRevisionId")
    if pointer:
        revision = database["cms_page_revisions"].find_one({"tenantId": tenant_id, "revisionId": pointer})
        if revision:
            snapshot = dict(revision.get("snapshot") or {})
            slug = str(document.get("document_key") or document.get("slug") or revision.get("pageSlug") or "")
            page_data = {
                "tenant_slug": document.get("tenant_slug"), "page_slug": slug,
                "id": document.get("pageId") or f"{document.get('tenant_slug')}:{slug}", **snapshot,
                "status": "live" if pointer == document.get("publishedRevisionId") else str(revision.get("state") or "draft"),
                "revisionId": revision.get("revisionId"), "revisionChecksum": revision.get("checksum"),
                "updated_at": revision.get("createdAt"),
            }
            from app.repositories.cmsrepo import compile_page_references
            return compile_page_references(database, page_data)
    from app.repositories.cmsrepo import compile_page_references
    return compile_page_references(database, dict(document.get("payload") or document))


def delete_page(
    db: Session,
    store: RuntimeDocumentStore,
    *,
    tenant_slug: str,
    page_slug: str,
) -> bool:
    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)
    db_name = tenant.mongo_db_name
    existing = store.get_document(
        collection=PAGE_COLLECTION,
        tenant_slug=tenant.slug,
        document_key=page_slug,
        database_name=db_name
    )
    if existing is None:
        return False
    mongo_db = get_runtime_mongo_database(get_settings(), database_name=db_name)
    result = mongo_db[PAGE_COLLECTION].delete_one({
        "tenant_slug": tenant.slug,
        "document_key": page_slug
    })
    _invalidate_publishing_pages_cache(tenant.slug, page_slug)
    db.commit()
    return result.deleted_count > 0


def upsert_page(
    db: Session,
    store: RuntimeDocumentStore,
    *,
    tenant_slug: str,
    actor_user_id: str,
    page_slug: str,
    payload: dict[str, object],
) -> dict[str, object]:
    tenant, _ = _ensure_seeded(db, store, tenant_slug)
    db_name = tenant.mongo_db_name
    page_payload = {
        "tenant_slug": tenant.slug,
        "page_slug": page_slug,
        "id": f"{tenant.slug}:{page_slug}",
        **payload,
        "updated_at": datetime.now(tz=UTC).isoformat(),
    }
    store.upsert_document(
        collection=PAGE_COLLECTION,
        tenant_slug=tenant.slug,
        document_key=page_slug,
        payload=page_payload,
        database_name=db_name
    )
    platform_repository.create_audit_event(
        db,
        tenant_id=str(tenant.id),
        actor_user_id=actor_user_id,
        action="publishing.page.upserted",
        subject_type="published_page",
        subject_id=page_slug,
        metadata_json={"status": page_payload["status"], "route_path": page_payload["route_path"]},
    )
    if page_payload["status"] == "live":
        platform_repository.enqueue_outbox_event(
            db,
            tenant_id=str(tenant.id),
            aggregate_id=page_slug,
            event_name="publishing.content.published",
            payload_json={"page_slug": page_slug, "route_path": page_payload["route_path"]},
        )
    db.commit()
    _invalidate_publishing_pages_cache(tenant.slug, page_slug)
    return page_payload


def get_discovery(db: Session, store: RuntimeDocumentStore, *, tenant_slug: str) -> dict[str, object]:
    tenant, blueprint = _ensure_seeded(db, store, tenant_slug)
    db_name = tenant.mongo_db_name
    document = store.get_document(
        collection=DISCOVERY_COLLECTION,
        tenant_slug=tenant.slug,
        document_key="discovery",
        database_name=db_name
    )
    if document is None:
        payload = _default_discovery(tenant, blueprint)
        store.upsert_document(
            collection=DISCOVERY_COLLECTION,
            tenant_slug=tenant.slug,
            document_key="discovery",
            payload=payload,
            database_name=db_name
        )
        return payload
    return document["payload"]


def upsert_discovery(
    db: Session,
    store: RuntimeDocumentStore,
    *,
    tenant_slug: str,
    actor_user_id: str,
    payload: dict[str, object],
) -> dict[str, object]:
    tenant, _ = _ensure_seeded(db, store, tenant_slug)
    db_name = tenant.mongo_db_name
    discovery_payload = {
        "tenant_slug": tenant.slug,
        **payload,
        "updated_at": datetime.now(tz=UTC).isoformat(),
    }
    store.upsert_document(
        collection=DISCOVERY_COLLECTION,
        tenant_slug=tenant.slug,
        document_key="discovery",
        payload=discovery_payload,
        database_name=db_name
    )
    platform_repository.create_audit_event(
        db,
        tenant_id=str(tenant.id),
        actor_user_id=actor_user_id,
        action="publishing.discovery.updated",
        subject_type="discovery_document",
        subject_id=tenant.slug,
        metadata_json={"card_count": len(discovery_payload["cards"])},
    )
    db.commit()
    _invalidate_publishing_discovery_cache(tenant.slug)
    return discovery_payload


def get_public_site_payload(
    db: Session,
    store: RuntimeDocumentStore,
    *,
    tenant_slug: str,
    page_slug: str,
) -> dict[str, object]:
    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)
    tenant_database = get_runtime_mongo_database(
        get_settings(),
        database_name=tenant.mongo_db_name,
    )
    pointer_rows = list(
        tenant_database["site_release_pointers"].find(
            {"tenantId": str(tenant.id)},
            {"_id": 0, "siteId": 1},
        )
    )
    if len(pointer_rows) > 1:
        raise RuntimeError(
            "Multiple public KCP site pointers require explicit site resolution."
        )
    kcp_page_exists = tenant_database["site_page_revisions"].find_one(
        {
            "recordType": "PageRevision",
            "tenantId": str(tenant.id),
        },
        {"_id": 1},
    )
    if kcp_page_exists and not pointer_rows:
        raise NotFoundError(
            "This KCP-governed site has no approved public release pointer."
        )
    active_kcp_pointer = None
    if pointer_rows:
        persistence = KcpPersistenceService(
            tenant_database,
            tenant_database,
            tenant_id=str(tenant.id),
        )
        publication = KcpPublicationService(persistence)
        active_kcp_pointer = publication.get_pointer(
            str(pointer_rows[0]["siteId"])
        )

    blueprint = get_blueprint(db, store, tenant_slug=tenant_slug)
    page = (
        get_page(db, store, tenant_slug=tenant_slug, page_slug=page_slug)
        if active_kcp_pointer is None
        else None
    )
    discovery = get_discovery(db, store, tenant_slug=tenant_slug)

    active_kcp_page = None
    if pointer_rows:
        route = "/" if page_slug in {"", "home"} else f"/{page_slug.lstrip('/')}"
        active_kcp_page = publication.active_page(
            site_id=str(pointer_rows[0]["siteId"]),
            route=route,
        )
        if active_kcp_page is None:
            raise NotFoundError(
                f"Public KCP release does not contain route '{route}'."
            )

    resolved_page = (
        {
            "id": active_kcp_page.pageRevisionId,
            "tenant_slug": tenant.slug,
            "page_slug": active_kcp_page.pageKey,
            "route_path": active_kcp_page.route,
            "status": "live",
            "layout": "kcp",
            "blocks": [
                node.model_dump(mode="json")
                for node in active_kcp_page.tree.nodes
            ],
            "kcp": {
                "pageRevisionId": active_kcp_page.pageRevisionId,
                "pageRevisionChecksum": active_kcp_page.checksum,
                "siteId": active_kcp_page.siteId,
                "pins": active_kcp_page.pins.model_dump(mode="json"),
                "publicPointerVersion": active_kcp_pointer["version"],
                "siteReleaseId": active_kcp_pointer["activeSiteReleaseId"],
                "siteReleaseChecksum": active_kcp_pointer["activeSiteChecksum"],
            },
        }
        if active_kcp_page is not None and active_kcp_pointer is not None
        else page
    )
    if resolved_page is None:
        raise NotFoundError(f"Page '{page_slug}' was not found.")
    resolved_discovery = discovery

    if "travel" in tenant.vertical_packs:
        dynamic_blocks = _travel_dynamic_blocks(db, tenant_id=str(tenant.id), page_slug=page_slug)
        if active_kcp_page is None and dynamic_blocks:
            resolved_page = {**page, "blocks": [*page["blocks"], *dynamic_blocks]}

        dynamic_cards = _travel_discovery_cards(db, tenant_id=str(tenant.id))
        if dynamic_cards:
            resolved_discovery = {**discovery, "cards": [*discovery["cards"], *dynamic_cards]}

    if "commerce" in tenant.vertical_packs:
        if active_kcp_page is None:
            commerce_page = _commerce_dynamic_page(
                db,
                tenant=tenant,
                blueprint=blueprint,
                page_slug=page_slug,
                base_page=resolved_page,
            )
            if commerce_page is not None:
                resolved_page = commerce_page

        commerce_cards = _commerce_discovery_cards(db, tenant_id=str(tenant.id))
        if commerce_cards:
            resolved_discovery = {**resolved_discovery, "cards": [*resolved_discovery["cards"], *commerce_cards]}

    if "hotel" in tenant.vertical_packs:
        hotel_blocks = _hotel_dynamic_blocks(store, tenant_slug=tenant_slug, page_slug=page_slug, database_name=tenant.mongo_db_name)
        if active_kcp_page is None and hotel_blocks:
            resolved_page = {**resolved_page, "blocks": [*resolved_page["blocks"], *hotel_blocks]}

        hotel_cards = _hotel_discovery_cards(store, tenant_slug=tenant_slug, database_name=tenant.mongo_db_name)
        if hotel_cards:
            resolved_discovery = {**resolved_discovery, "cards": [*resolved_discovery["cards"], *hotel_cards]}

    return {
        "tenant_slug": tenant_slug,
        "business_label": blueprint.get("business_label", ""),
        "public_theme": (blueprint.get("brandAssets") or {}).get("public_theme", blueprint.get("public_theme", {})),
        "public_navigation": blueprint.get("public_navigation", []),
        "permalinkDetails": blueprint.get("permalinkDetails", {}),
        "vocabulary": blueprint.get("vocabulary", {}),
        "page": resolved_page,
        "discovery": resolved_discovery,
    }


def get_publishing_overview(
    db: Session,
    store: RuntimeDocumentStore,
    *,
    tenant_slug: str,
) -> dict[str, object]:
    tenant, blueprint = _ensure_seeded(db, store, tenant_slug)
    pages = list_pages(db, store, tenant_slug=tenant_slug)
    live_pages = [page for page in pages if page["status"] == "live"]
    preview_pages = [page for page in pages if page["status"] == "preview"]
    discovery = get_discovery(db, store, tenant_slug=tenant_slug)
    
    return {
        "tenant_id": tenant.slug,
        "tenant_record_id": str(tenant.id),
        "blueprint_version": blueprint.get("version", 1),
        "routes": len(blueprint.get("routes", [])),
        "public_navigation_items": len(blueprint.get("public_navigation", [])),
        "admin_navigation_items": len(blueprint.get("admin_navigation", [])),
        "live_pages": len(live_pages),
        "preview_pages": len(preview_pages),
        "discovery_cards": len(discovery["cards"]),
        "seo_indexing_state": "ready" if live_pages else "draft_only",
    }
