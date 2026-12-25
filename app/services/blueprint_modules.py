from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from app.services.blueprint_v2 import BlueprintService


CMS_MODULES = [
    "tenant-dashboard", "kalpstudio", "analytics", "forms", "marketing-hub", "prompts-tenant",
    "business-setting", "users-tenant", "cms", "media", "sync-engine", "branding",
    "seo", "proposal-builder", "engagement", "commenting", "content_types",
]
CMS_FEATURES = ["testimonials", "whatsapp_messaging"]

COMMERCE_MODULES = [*CMS_MODULES, "catalog", "ecommerce"]
COMMERCE_FEATURES = [*CMS_FEATURES, "fulfillment_module", "ai_photoshoot"]
TRAVEL_FEATURES = [*CMS_FEATURES, "travel-packages", "travel-departures", "travel-leads", "travel-hotels", "travel-activities", "travel-transfers", "travel-locations", "travel-customers", "travel-bookings", "travel-invoices", "travel-invoice-settings"]
HOTEL_FEATURES = [*CMS_FEATURES, "tenant-dashboard", "analytics", "hotel-bookings", "availability", "rooms", "hotel-guests", "housekeeping", "maintenance", "room-types", "pricing", "meal-plans", "amenity-manager", "pages-cms", "media", "gallery", "nearby-places", "hotel-testimonials", "hotel-staff", "hotel-reports", "hotel-overview", "hotel-policies", "business-setting", "hotel-documents"]

PROFILES: dict[str, dict[str, Any]] = {
    "travel": {"key":"travel-authoring-v1", "verticals":["cms","travel"], "modules":[*CMS_MODULES,"travel"], "features":TRAVEL_FEATURES, "templateKey":None},
    "hotel": {"key":"hotel-single-property-v1", "verticals":["cms","hotel"], "modules":[*CMS_MODULES,"hotel","hotel-bookings"], "features":HOTEL_FEATURES, "templateKey":None},
    "cms": {
        "key": "cms-v1", "verticals": ["cms"], "modules": CMS_MODULES,
        "features": CMS_FEATURES, "templateKey": "kalp-cms-v1",
    },
    "commerce": {
        "key": "commerce-v1", "verticals": ["cms", "commerce"], "modules": COMMERCE_MODULES,
        "features": COMMERCE_FEATURES, "templateKey": "kalp-ecommerce-v2",
    },
}


def normalize_vertical(value: Any) -> Literal["cms", "commerce", "hotel", "travel"]:
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    lowered = {str(item).strip().lower() for item in items}
    if "hotel" in lowered: return "hotel"
    if "travel" in lowered: return "travel"
    return "commerce" if lowered.intersection({"commerce", "ecommerce", "e-commerce"}) else "cms"


def profile_for_vertical(
    value: Any,
    *,
    approved_projection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if approved_projection and approved_projection.get("adminModules"):
        template_keys = approved_projection.get("templateKeys") or []
        return {
            "key": (
                f"{approved_projection['key']}@{approved_projection['version']}"
            ),
            "verticals": [approved_projection["key"]],
            "modules": list(approved_projection["adminModules"]),
            "features": list(approved_projection.get("featureFlags") or []),
            "templateKey": template_keys[0] if template_keys else None,
            "source": "approved-vertical-definition",
            "definitionChecksum": approved_projection["checksum"],
        }
    # Packs compose capabilities. A primary presentation vertical must not discard
    # the other requested operational domains (for example Hotel + Travel).
    items = value.replace(',', ' ').split() if isinstance(value, str) else value if isinstance(value, list) else []
    requested = {str(item).strip().lower() for item in items}
    if requested.intersection({'ecommerce', 'e-commerce'}):
        requested.add('commerce')
    domains = [key for key in ('commerce', 'hotel', 'travel') if key in requested]
    if len(domains) < 2:
        return dict(PROFILES[domains[0] if domains else 'cms'])
    profiles = [PROFILES[key] for key in domains]
    return {
        'key': '+'.join(domains) + '-v1',
        'verticals': list(dict.fromkeys(item for profile in profiles for item in profile['verticals'])),
        'modules': list(dict.fromkeys(item for profile in profiles for item in profile['modules'])),
        'features': list(dict.fromkeys(item for profile in profiles for item in profile['features'])),
        # A composed business selects its website template independently.
        'templateKey': None,
    }


def apply_profile(
    database: Any,
    *,
    tenant_id: str,
    tenant_slug: str,
    actor_id: str,
    vertical: Any,
    approved_projection: dict[str, Any] | None = None,
    mode: Literal["merge", "reset"] = "merge",
) -> dict[str, Any]:
    profile = profile_for_vertical(vertical, approved_projection=approved_projection)
    service = BlueprintService(database)
    v2_doc = database["business_blueprints_v2"].find_one({})
    if not v2_doc:
        v2_doc = service.create_or_migrate(tenant_id=tenant_id, tenant_slug=tenant_slug).blueprint.model_dump(mode="json")
    platform_cfg = v2_doc.get("platform") if isinstance(v2_doc.get("platform"), dict) else {}
    canonical_packs = platform_cfg.get("packs")
    existing_modules = v2_doc.get("enabled_modules") if isinstance(v2_doc.get("enabled_modules"), list) else (platform_cfg.get("modules") if isinstance(platform_cfg.get("modules"), list) else [])
    existing_features = v2_doc.get("enabled_features") if isinstance(v2_doc.get("enabled_features"), list) else (platform_cfg.get("features") if isinstance(platform_cfg.get("features"), list) else [])
    existing_order = v2_doc.get("admin_navigation_order") if isinstance(v2_doc.get("admin_navigation_order"), list) else []
    modules = profile["modules"] if mode == "reset" else list(dict.fromkeys([*existing_modules, *profile["modules"]]))
    features = profile["features"] if mode == "reset" else list(dict.fromkeys([*existing_features, *profile["features"]]))
    navigation_order = profile["modules"] if mode == "reset" else list(dict.fromkeys([*existing_order, *profile["modules"]]))
    now = datetime.now(UTC)
    current_version = int(((v2_doc.get("metadata") or {}).get("blueprintVersion") or 1))
    next_version = current_version + 1
    database["business_blueprints_v2"].update_one(
        {"tenant.id": tenant_id},
        {"$set": {
            "tenant.slug": tenant_slug,
            "enabled_modules": modules,
            "enabled_features": features,
            "admin_navigation_order": navigation_order,
            "platform.modules": modules,
            "platform.features": features,
            "platform.packs": canonical_packs or profile["verticals"],
            "moduleProfile": {
                "key": profile["key"],
                "verticals": profile["verticals"],
                "source": profile.get("source", "legacy-code-profile"),
                "definitionChecksum": profile.get("definitionChecksum"),
                "appliedAt": now,
                "appliedBy": actor_id,
            },
            "metadata.blueprintVersion": next_version,
            "audit.updatedAt": now,
            "audit.updatedBy": actor_id,
        }},
        upsert=True,
    )
    database["business_audit_events"].insert_one({
        "tenantId": tenant_id, "actorId": actor_id, "action": "blueprint.modules.profile.applied",
        "profileKey": profile["key"], "mode": mode, "modules": modules, "features": features, "createdAt": now,
    })
    return {
        "profile": profile, "mode": mode, "enabled_modules": modules,
        "enabled_features": features, "admin_navigation_order": navigation_order,
        "blueprintVersion": next_version,
    }
