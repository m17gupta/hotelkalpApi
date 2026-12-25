"""PostgreSQL-backed vertical, module, business-count, and insight projection for AI Dashboard."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    BusinessAllocationModel,
    BusinessLifecycleModel,
    PlatformVerticalConfigModel,
    TenantModel,
    TenantWebsiteDomainModel,
    TenantWebsiteModel,
    VerticalDefinitionModel,
)
from app.services.business_allocations import (
    MODULE_DEFINITIONS,
    SHARED,
    VERTICAL_ALIASES,
    VERTICALS,
)

# Concise domain-specific saturated blueprints & shared-module affinity per vertical.
_VERTICAL_INSIGHT_PROFILES: dict[str, dict[str, Any]] = {
    "commerce": {
        "essential_extra": [
            "Product Catalog, SKUs & Attribute Sets",
            "Collections & Category Hierarchy",
            "Smart Cart, Checkout & Payment Gateways",
            "Order Lifecycle & Tax/Invoice Rules",
        ],
        "good_to_have_extra": [
            "Coupons, Discounts & Promo Rules",
            "Ratings, Reviews & Q&A",
            "Abandoned Cart Recovery & Wishlist",
            "Multi-Warehouse Inventory & Courier Tracking",
            "CRM Contacts & Growth Studio Campaigns",
        ],
        "channels": ["D2C Web Storefront", "Admin Catalog & Orders", "Mobile Commerce App", "Payment & Courier Webhooks"],
        "saturated_pillars": {
            "core_domain": "Products, SKUs, Categories, Attributes & Attribute Sets, Pricing Rules",
            "operations": "Cart, Express Checkout, Order Fulfillment, Returns & Multi-Warehouse Stock",
            "channels": "Live Storefront, Custom Domains, Mobile Store & Social Catalog",
            "finance": "UPI/Card Gateways, GST Tax Rules & Order Invoices",
            "retention": "Customer Accounts, Reviews, Coupons, Loyalty & Abandoned Cart Recovery",
            "analytics_ai": "Conversion Funnel, Cohort Revenue & AI Merchandising/Support",
        },
    },
    "portfolio": {
        "essential_extra": [
            "Website Pages, Navigation & Governed Publishing (CMS)",
            "Brand Identity, Media Library & Lead/Enquiry Forms",
            "SEO Metadata & Custom Domain Routing",
        ],
        "good_to_have_extra": [
            "Appointment & Consultation Booking System",
            "CRM Contacts, Follow-ups & Pipeline Notes",
            "Testimonials, Case Studies / Projects Showcase",
            "Growth Studio & Business Map / Directions",
        ],
        "channels": ["Public Business Website", "Admin Studio & CMS", "Enquiry & Appointment Booking Links", "Mobile Presence"],
        "saturated_pillars": {
            "core_domain": "Pages, Services/Projects Showcase, Testimonials, Media Library & Branding",
            "operations": "Lead Capture Forms, Appointment Scheduling & Client Intake",
            "channels": "SEO-Ready Public Website, Custom Domain + SSL & Mobile View",
            "finance": "Proposals, Consultation Quotes & Invoice Links",
            "retention": "CRM Contacts, Automated Email/WhatsApp Follow-ups",
            "analytics_ai": "Lead Attribution, Traffic Insights & AI Website Assistant",
        },
    },
    "hotel": {
        "essential_extra": [
            "Room Types, Physical Rooms & Rate Plans",
            "Reservations, Availability Calendar & Guest Folios",
            "Stay Invoices, Advance Deposits & Payments",
        ],
        "good_to_have_extra": [
            "Housekeeping, Maintenance & Staff Shifts",
            "In-Room Kitchen / Restaurant & KOT Billing",
            "Guest QR Self-Check-in & Nearby Places Guide",
            "Competitive Rate Benchmarking & Yield Analytics",
        ],
        "channels": ["Direct Booking Website", "Front-Desk Admin & Mobile", "Guest QR Portal", "Walk-in & OTA Source Tracking"],
        "saturated_pillars": {
            "core_domain": "Properties, Room Types, Rooms, Meal Plans & Amenities",
            "operations": "Reservations, Check-in/out, Housekeeping, Maintenance & Kitchen/Dining",
            "channels": "Direct Booking Engine, Guest QR Portal & Mobile Operations",
            "finance": "Folios, Advance Deposits, Split Payments & GST Stay Invoices",
            "retention": "Guest Profiles, Repeat Stay Preferences & Review Management",
            "analytics_ai": "Occupancy, ADR/RevPAR Yield & AI Concierge",
        },
    },
    "travel": {
        "essential_extra": [
            "Tour Packages, Day-Wise Itineraries & Locations",
            "Fixed Departure Dates & Pricing Slabs",
            "Enquiries, Bookings & Traveller Records",
        ],
        "good_to_have_extra": [
            "Transfers Catalog & Hotel Supplier Allocations",
            "Automated Proforma / GST Travel Invoices",
            "CRM Follow-up & Custom Quote Builder",
        ],
        "channels": ["Travel Showcase Website", "Admin Itinerary Builder", "Quote & Booking Portal", "Mobile Agent App"],
        "saturated_pillars": {
            "core_domain": "Packages, Itineraries, Destinations, Departures & Transfers",
            "operations": "Lead Enquiries, Custom Quotes, Supplier Hotel Allocations & Bookings",
            "channels": "Package Storefront, Custom Domains & Shareable Itinerary Proposals",
            "finance": "Deposit Schedules, Multi-Stage Payments & Travel Invoices",
            "retention": "Traveller CRM, Pre-Trip Reminders & Post-Trip Reviews",
            "analytics_ai": "Departure Fill Rate, Route Revenue & AI Itinerary Planner",
        },
    },
    "rental": {
        "essential_extra": [
            "Rental Fleet / Asset Categories & Units",
            "Availability Calendar & Hourly/Daily Rate Rules",
            "Rental Quotes, Bookings & Handover/Returns",
        ],
        "good_to_have_extra": [
            "Damage Inspections & Security Deposit Ledger",
            "Late Charges & Settlement Workflows",
            "CRM Customer Verification & Location Map",
        ],
        "channels": ["Booking Storefront", "Fleet Operations Admin", "Mobile Handover/Inspection App"],
        "saturated_pillars": {
            "core_domain": "Fleet Assets, Categories, Rate Cards & Availability Calendar",
            "operations": "Quotes, Bookings, Pickup Handover, Condition Inspections & Returns",
            "channels": "Online Rental Catalog & Mobile Field Ops",
            "finance": "Security Deposits, Extra Charges, Refunds & Final Settlement",
            "retention": "Verified Renter Profiles & Repeat Booking Discounts",
            "analytics_ai": "Fleet Utilization %, Idle Days & Maintenance Forecasting",
        },
    },
    "restaurant": {
        "essential_extra": [
            "Digital QR & Web Menu with Categories/Add-ons",
            "Table Management, Reservations & Dine-in Orders",
            "Online Pickup / Takeaway Ordering",
        ],
        "good_to_have_extra": [
            "Kitchen Display / KOT & Split Table Billing",
            "Coupons, Happy-Hour Discounts & Loyalty",
            "Guest Feedback & Table QR Ordering",
        ],
        "channels": ["QR Table Menu", "Takeaway Storefront", "POS / Kitchen Admin", "Mobile Staff App"],
        "saturated_pillars": {
            "core_domain": "Menu Items, Modifiers, Combos & Table Layouts",
            "operations": "Table Reservations, Dine-in KOT, Pickup & Delivery Dispatch",
            "channels": "QR Table Ordering, Web Menu & Direct Takeaway Link",
            "finance": "Split Bills, Taxes/Service Charge & Instant UPI Checkout",
            "retention": "Diner CRM, Loyalty Coupons & Feedback Loops",
            "analytics_ai": "Table Turn Time, Dish Margin & Peak Hour Forecasting",
        },
    },
    "service": {
        "essential_extra": [
            "Service Catalog, Duration & Pricing",
            "Real-Time Appointment Slot & Staff Scheduling",
            "Client Directory & Booking Confirmations",
        ],
        "good_to_have_extra": [
            "WhatsApp / SMS Appointment Reminders",
            "Client Session History, Notes & Intake Forms",
            "Service Packages, Coupons & Online Prepayment",
        ],
        "channels": ["Public Booking Page", "Staff Calendar Admin", "Mobile Schedule App", "WhatsApp/Email Reminders"],
        "saturated_pillars": {
            "core_domain": "Services, Staff Availability, Slots & Intake Forms",
            "operations": "Slot Booking, Rescheduling, Attendance & Follow-up Tasks",
            "channels": "24/7 Self-Booking Portal & Calendar Sync",
            "finance": "Booking Deposits, Packages & Service Invoices",
            "retention": "Client History CRM, Automated Recall & Referral Discounts",
            "analytics_ai": "Staff Utilization, No-Show Rate & Rebooking Prompts",
        },
    },
    "real_estate": {
        "essential_extra": [
            "Projects, Units & Property Listings",
            "Floorplans, Location Map & Inquiry Capture",
            "Lead CRM & Site Visit Scheduler",
        ],
        "good_to_have_extra": [
            "Broker / Channel Partner Access",
            "Automated Brochure & Proposal Sharing",
            "EMI / Payment Milestone Tracker",
        ],
        "channels": ["Property Showcase Website", "Broker/Lead CRM Admin", "WhatsApp & Visit Reminders"],
        "saturated_pillars": {
            "core_domain": "Projects, Property Listings, Amenities & Floorplans",
            "operations": "Lead Capture, Site Visit Scheduling & Broker Assignment",
            "channels": "Interactive Property Portal, 3D/Map View & Brochure Links",
            "finance": "Unit Pricing, Booking Tokens & Payment Schedules",
            "retention": "Buyer CRM & Automated Follow-up Drip",
            "analytics_ai": "Lead-to-Visit Conversion & Project Demand Insights",
        },
    },
    "clinic": {
        "essential_extra": [
            "Doctor Directory, Departments & Appointment Queue",
            "Patient Records & Visit History",
            "Lab Tests & Prescription Workflows",
        ],
        "good_to_have_extra": [
            "Medicine Inventory & Pharmacy Billing",
            "Bed / IPD Management & Follow-up Reminders",
            "Patient Portal & Digital Reports",
        ],
        "channels": ["Patient Booking Portal", "Doctor/Reception Admin", "WhatsApp Appointment Alerts"],
        "saturated_pillars": {
            "core_domain": "Doctors, Departments, Services, Lab Tests & Beds",
            "operations": "Token Queue, Appointments, Consultations & Prescriptions",
            "channels": "Online Appointment Booking & Patient Notifications",
            "finance": "Consultation, Lab & Pharmacy Invoices",
            "retention": "Patient History CRM & Recall Reminders",
            "analytics_ai": "Doctor Utilization, Turnaround Time & Follow-up Adherence",
        },
    },
}


def normalize_vertical_key(raw_value: str | None) -> str:
    """Normalize tenant or config vertical strings to canonical vertical keys."""
    raw = str(raw_value or "").strip().lower()
    if not raw:
        return "portfolio"
    token = raw.split(",")[0].strip().replace("-", "_")
    if token == "real_estate":
        return "real_estate"
    return VERTICAL_ALIASES.get(token, token)


def _mask_database_target(database_url: str) -> dict[str, str]:
    parsed = urlparse(database_url or "")
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    db_name = (parsed.path or "").lstrip("/")
    return {
        "dialect": parsed.scheme.split("+")[0] if parsed.scheme else "unknown",
        "host": host or "local",
        "database": db_name or "default",
    }


def probe_postgres_status(db: Session, settings: Settings) -> dict[str, Any]:
    """Verify live PostgreSQL connectivity and read-only table row counts without exposing secrets."""
    target = _mask_database_target(settings.database_url)
    tracked_tables = (
        "platform_vertical_configs",
        "vertical_definitions",
        "tenants",
        "business_allocations",
        "tenant_websites",
        "tenant_website_domains",
    )
    started = time.perf_counter()
    try:
        counts_sql = ", ".join(f"(SELECT COUNT(*) FROM {t}) AS {t}" for t in tracked_tables)
        row = db.execute(text(f"SELECT 1 AS ok, {counts_sql}")).mappings().first()
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        table_counts: dict[str, int | None] = {
            name: int(row[name] or 0) if row else 0 for name in tracked_tables
        }
        return {
            "connected": bool(row and row["ok"] == 1),
            "latency_ms": latency_ms,
            "dialect": db.get_bind().dialect.name,
            "host": target["host"],
            "database": target["database"],
            "tables": table_counts,
            "error": None,
        }
    except Exception:
        # Fallback if any tracked table does not exist yet
        try:
            db.rollback()
            ping = db.execute(text("SELECT 1")).scalar()
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            inspector = inspect(db.get_bind())
            table_counts = {}
            for table_name in tracked_tables:
                if inspector.has_table(table_name):
                    table_counts[table_name] = int(db.execute(text(f"SELECT COUNT(*) FROM {table_name}")).scalar() or 0)
                else:
                    table_counts[table_name] = None
            return {
                "connected": ping == 1,
                "latency_ms": latency_ms,
                "dialect": db.get_bind().dialect.name,
                "host": target["host"],
                "database": target["database"],
                "tables": table_counts,
                "error": None,
            }
        except Exception as inner_exc:
            return {
                "connected": False,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "dialect": target["dialect"],
                "host": target["host"],
                "database": target["database"],
                "tables": {name: None for name in tracked_tables},
                "error": f"{type(inner_exc).__name__}",
            }


def _build_vertical_insights(
    vertical_key: str,
    db_features: list[dict[str, Any]],
    vertical_modules: list[dict[str, Any]],
    websites_count: int,
    domains_count: int,
) -> dict[str, Any]:
    profile = _VERTICAL_INSIGHT_PROFILES.get(vertical_key, {})

    essential_from_db = [
        str(f.get("label") or f.get("key") or "").strip()
        for f in db_features
        if f.get("required") is True
    ]
    recommended_from_db = [
        str(f.get("label") or f.get("key") or "").strip()
        for f in db_features
        if not f.get("required") and (f.get("recommended") is True or f.get("defaultEnabled") is True)
    ]
    optional_from_db = [
        str(f.get("label") or f.get("key") or "").strip()
        for f in db_features
        if not f.get("required") and not f.get("recommended") and not f.get("defaultEnabled")
    ]

    essential = list(dict.fromkeys([*essential_from_db, *profile.get("essential_extra", [])]))
    if not essential and vertical_modules:
        essential = [m["label"] for m in vertical_modules[:3]]

    good_to_have = list(
        dict.fromkeys([*recommended_from_db, *optional_from_db, *profile.get("good_to_have_extra", [])])
    )

    return {
        "essential": essential,
        "good_to_have": good_to_have,
        "channels": profile.get("channels", ["Public Website", "Admin Workspace", "Mobile App"]),
        "live_channel_counts": {
            "websites": websites_count,
            "active_domains": domains_count,
        },
        "saturated_blueprint": profile.get(
            "saturated_pillars",
            {
                "core_domain": "Core domain entities, categories & pricing rules",
                "operations": "End-to-end bookings/orders & staff workflows",
                "channels": "Storefront/Website, Admin & Mobile touchpoints",
                "finance": "Payments, GST/Tax rules & invoicing",
                "retention": "CRM, coupons/loyalty & automated follow-ups",
                "analytics_ai": "Utilization, conversion metrics & AI assistant",
            },
        ),
    }


def compute_platform_verticals_overview(db: Session, settings: Settings) -> dict[str, Any]:
    """Build live DB-backed verticals, modules, business counts, and insights for AI Dashboard."""
    pg_status = probe_postgres_status(db, settings)

    pvc_rows = db.scalars(
        select(PlatformVerticalConfigModel).order_by(PlatformVerticalConfigModel.vertical_key)
    ).all()
    pvc_by_key = {row.vertical_key.strip().lower(): row for row in pvc_rows}

    vd_rows = db.scalars(select(VerticalDefinitionModel)).all()
    vd_by_key = {row.vertical_key.strip().lower(): row for row in vd_rows}

    tenants = db.scalars(select(TenantModel).order_by(TenantModel.created_at.desc())).all()
    allocations = db.scalars(select(BusinessAllocationModel)).all()
    alloc_by_tenant = {a.tenant_id: a for a in allocations}

    websites = db.scalars(select(TenantWebsiteModel)).all()
    website_by_tenant = {w.tenant_id: w for w in websites}

    domains = db.scalars(
        select(TenantWebsiteDomainModel).where(TenantWebsiteDomainModel.active.is_(True))
    ).all()
    primary_domain_by_tenant: dict[str, str] = {}
    domain_count_by_tenant: dict[str, int] = {}
    for dom in domains:
        domain_count_by_tenant[dom.tenant_id] = domain_count_by_tenant.get(dom.tenant_id, 0) + 1
        if dom.is_primary or dom.tenant_id not in primary_domain_by_tenant:
            primary_domain_by_tenant[dom.tenant_id] = dom.host

    lifecycles = db.scalars(select(BusinessLifecycleModel)).all()
    lifecycle_by_tenant = {lc.tenant_id: lc.status for lc in lifecycles}

    # Count how many tenants have each module enabled in BusinessAllocationModel.
    module_enabled_counts: dict[str, int] = {}
    for alloc in allocations:
        for mod_key, enabled in (alloc.modules_json or {}).items():
            if enabled is True:
                module_enabled_counts[mod_key] = module_enabled_counts.get(mod_key, 0) + 1

    # Group tenants by normalized vertical key.
    tenants_by_vertical: dict[str, list[dict[str, Any]]] = {}
    raw_pack_counts_by_vertical: dict[str, dict[str, int]] = {}
    websites_count_by_vertical: dict[str, int] = {}
    domains_count_by_vertical: dict[str, int] = {}

    for tenant in tenants:
        raw_vertical = (tenant.vertical_packs or tenant.business_type or "unspecified").strip() or "unspecified"
        norm_key = normalize_vertical_key(raw_vertical)
        alloc = alloc_by_tenant.get(tenant.id)
        enabled_modules = (
            [k for k, v in (alloc.modules_json or {}).items() if v is True]
            if alloc
            else list(tenant.feature_flags or [])
        )
        website = website_by_tenant.get(tenant.id)
        primary_domain = primary_domain_by_tenant.get(tenant.id)

        tenants_by_vertical.setdefault(norm_key, []).append(
            {
                "id": tenant.id,
                "slug": tenant.slug,
                "display_name": tenant.display_name,
                "raw_vertical": raw_vertical,
                "infra_mode": tenant.infra_mode or "standard",
                "primary_domain": primary_domain,
                "website_status": website.status if website else None,
                "enabled_modules": enabled_modules,
                "status": lifecycle_by_tenant.get(tenant.id, "active"),
            }
        )
        pack_map = raw_pack_counts_by_vertical.setdefault(norm_key, {})
        pack_map[raw_vertical] = pack_map.get(raw_vertical, 0) + 1
        if website:
            websites_count_by_vertical[norm_key] = websites_count_by_vertical.get(norm_key, 0) + 1
        domains_count_by_vertical[norm_key] = (
            domains_count_by_vertical.get(norm_key, 0) + domain_count_by_tenant.get(tenant.id, 0)
        )

    all_keys = sorted(
        set(pvc_by_key.keys()) | set(VERTICALS.keys()) | set(tenants_by_vertical.keys())
    )

    vertical_items: list[dict[str, Any]] = []
    for v_key in all_keys:
        pvc = pvc_by_key.get(v_key)
        vd = vd_by_key.get(v_key)
        alloc_meta = VERTICALS.get(v_key, {})
        alloc_modules: dict[str, list[str]] = alloc_meta.get("modules", {}) or {}
        essential_module_set = set((alloc_meta.get("essentials") or {}).get("modules", []) or [])

        vertical_modules = []
        for mod_key, features_list in alloc_modules.items():
            short_label = mod_key.split(".")[-1].replace("_", " ").title()
            vertical_modules.append(
                {
                    "key": mod_key,
                    "label": short_label,
                    "features": list(features_list),
                    "is_essential": mod_key in essential_module_set,
                    "enabled_businesses_count": module_enabled_counts.get(mod_key, 0),
                }
            )

        db_features = list(pvc.features or []) if pvc else []
        v_tenants = tenants_by_vertical.get(v_key, [])
        v_websites = websites_count_by_vertical.get(v_key, 0)
        v_domains = domains_count_by_vertical.get(v_key, 0)

        vertical_items.append(
            {
                "vertical_key": v_key,
                "label": pvc.label if pvc else alloc_meta.get("label") or v_key.replace("_", " ").title(),
                "tagline": pvc.tagline if pvc else alloc_meta.get("reason") or "",
                "industry": pvc.industry if pvc else "",
                "status": pvc.status if pvc else alloc_meta.get("status", "unseeded"),
                "seeded_in_pg": pvc is not None,
                "in_allocation_catalog": v_key in VERTICALS,
                "vertical_definition": (
                    {
                        "lifecycle_status": vd.lifecycle_status,
                        "current_version": vd.current_version,
                        "approved_version": vd.approved_version,
                    }
                    if vd
                    else None
                ),
                "business_types": list(pvc.business_types or []) if pvc else [],
                "defaults": dict(pvc.defaults or {}) if pvc else {},
                "businesses_count": len(v_tenants),
                "raw_pack_counts": raw_pack_counts_by_vertical.get(v_key, {}),
                "websites_count": v_websites,
                "active_domains_count": v_domains,
                "businesses": v_tenants,
                "modules": vertical_modules,
                "db_features": db_features,
                "insights": _build_vertical_insights(
                    v_key,
                    db_features,
                    vertical_modules,
                    v_websites,
                    v_domains,
                ),
            }
        )

    # Sort with DB-seeded + highest business count first.
    vertical_items.sort(key=lambda item: (not item["seeded_in_pg"], -item["businesses_count"], item["vertical_key"]))

    shared_modules = []
    for mod_key, sub_features in SHARED.items():
        meta = MODULE_DEFINITIONS.get(mod_key, {})
        shared_modules.append(
            {
                "key": mod_key,
                "label": meta.get("label", mod_key),
                "group": meta.get("group", "Shared"),
                "owner": meta.get("owner", ""),
                "features": list(sub_features),
                "enabled_businesses_count": module_enabled_counts.get(mod_key, 0),
            }
        )

    return {
        "postgres": pg_status,
        "summary": {
            "total_verticals_in_db": len(pvc_rows),
            "total_vertical_definitions": len(vd_rows),
            "total_verticals_catalog": len(vertical_items),
            "total_businesses": len(tenants),
            "total_allocations": len(allocations),
            "total_shared_modules": len(shared_modules),
            "total_websites": len(websites),
            "total_active_domains": len(domains),
        },
        "shared_modules": shared_modules,
        "verticals": vertical_items,
        "api_source": "kalp-business-api",
    }
