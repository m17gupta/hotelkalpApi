"""100% PostgreSQL-backed vertical, module, feature, business-count, and insight projection."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    BusinessAllocationModel,
    BusinessLifecycleModel,
    CatalogModuleModel,
    CatalogVerticalModel,
    TenantModel,
    TenantWebsiteDomainModel,
    TenantWebsiteModel,
    VerticalDefinitionModel,
)


def _normalize_vertical_key(raw_value: str | None) -> str:
    raw = str(raw_value or "").strip().lower()
    if not raw:
        return "portfolio"
    return raw.split(",")[0].strip().replace("-", "_")


def probe_postgres_status(db: Session, settings: Settings) -> dict[str, Any]:
    """Verify live PostgreSQL connectivity and table counts without exposing host, port, or DB name."""
    del settings  # Never leak connection metadata to browser responses.
    tracked_tables = (
        "catalog_verticals",
        "catalog_modules",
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
            "tables": table_counts,
            "error": None,
        }
    except Exception:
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
                "tables": table_counts,
                "error": None,
            }
        except Exception as inner_exc:
            return {
                "connected": False,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "tables": {name: None for name in tracked_tables},
                "error": f"{type(inner_exc).__name__}",
            }


def _feature_pill_label(feature: Any) -> str:
    if isinstance(feature, dict):
        return str(feature.get("title") or feature.get("slug") or feature.get("key") or "").strip()
    return str(feature).strip()


def compute_platform_verticals_overview(db: Session, settings: Settings) -> dict[str, Any]:
    """Build 100% live PostgreSQL-backed verticals, modules, features, and business counts."""
    pg_status = probe_postgres_status(db, settings)

    cat_v_rows = db.scalars(
        select(CatalogVerticalModel).order_by(CatalogVerticalModel.slug)
    ).all()
    cat_v_by_key = {row.slug.strip().lower(): row for row in cat_v_rows}

    cat_m_rows = db.scalars(
        select(CatalogModuleModel).order_by(CatalogModuleModel.slug)
    ).all()
    cat_mods_by_vertical: dict[str, list[CatalogModuleModel]] = {}
    cat_shared_mods: list[CatalogModuleModel] = []
    for mod in cat_m_rows:
        if mod.vertical is None or mod.type == "shared":
            cat_shared_mods.append(mod)
        else:
            cat_mods_by_vertical.setdefault(mod.vertical.strip().lower(), []).append(mod)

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

    module_enabled_counts: dict[str, int] = {}
    for alloc in allocations:
        for mod_key, enabled in (alloc.modules_json or {}).items():
            if enabled is True:
                module_enabled_counts[mod_key] = module_enabled_counts.get(mod_key, 0) + 1

    tenants_by_vertical: dict[str, list[dict[str, Any]]] = {}
    raw_pack_counts_by_vertical: dict[str, dict[str, int]] = {}
    websites_count_by_vertical: dict[str, int] = {}
    domains_count_by_vertical: dict[str, int] = {}

    for tenant in tenants:
        raw_vertical = (tenant.vertical_packs or tenant.business_type or "unspecified").strip() or "unspecified"
        norm_key = _normalize_vertical_key(raw_vertical)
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

    vertical_items: list[dict[str, Any]] = []
    for cat_v in cat_v_rows:
        v_key = cat_v.slug.strip().lower()
        vd = vd_by_key.get(v_key)
        raw_insights = dict(cat_v.insights or {})

        vertical_modules = []
        for mod in cat_mods_by_vertical.get(v_key, []):
            mod_active = (mod.status or "active") == "active"
            mod_features = list(mod.features or [])
            active_feature_labels = [
                _feature_pill_label(f)
                for f in mod_features
                if _feature_pill_label(f)
                and mod_active
                and bool(f.get("is_active", True) if isinstance(f, dict) else True)
            ]
            vertical_modules.append(
                {
                    "key": mod.slug,
                    "label": mod.title,
                    "status": mod.status,
                    "tier": mod.tier or "essential",
                    "features": active_feature_labels,
                    "feature_items": [
                        {
                            **(f if isinstance(f, dict) else {"title": str(f), "slug": str(f), "key": str(f)}),
                            "is_active": bool(f.get("is_active", True) if isinstance(f, dict) else True),
                            "status": "active" if (not isinstance(f, dict) or bool(f.get("is_active", True))) else "inactive",
                            "effective_active": mod_active and (not isinstance(f, dict) or bool(f.get("is_active", True))),
                        }
                        for f in mod_features
                    ],
                    "is_essential": (mod.tier or "essential") == "essential",
                    "enabled_businesses_count": module_enabled_counts.get(mod.slug, 0),
                }
            )

        v_tenants = tenants_by_vertical.get(v_key, [])
        v_websites = websites_count_by_vertical.get(v_key, 0)
        v_domains = domains_count_by_vertical.get(v_key, 0)

        vertical_items.append(
            {
                "vertical_key": v_key,
                "label": cat_v.title,
                "tagline": cat_v.tagline or "",
                "industry": cat_v.industry or "",
                "status": cat_v.status,
                "seeded_in_pg": True,
                "in_allocation_catalog": True,
                "vertical_definition": (
                    {
                        "lifecycle_status": vd.lifecycle_status,
                        "current_version": vd.current_version,
                        "approved_version": vd.approved_version,
                    }
                    if vd
                    else None
                ),
                "business_types": [],
                "defaults": {},
                "businesses_count": len(v_tenants),
                "raw_pack_counts": raw_pack_counts_by_vertical.get(v_key, {}),
                "websites_count": v_websites,
                "active_domains_count": v_domains,
                "businesses": v_tenants,
                "modules": vertical_modules,
                "db_features": [],
                "insights": {
                    "essential": list(raw_insights.get("essential") or []),
                    "good_to_have": list(raw_insights.get("good_to_have") or []),
                    "channels": list(raw_insights.get("channels") or []),
                    "live_channel_counts": {
                        "websites": v_websites,
                        "active_domains": v_domains,
                    },
                    "saturated_blueprint": dict(raw_insights.get("saturated_blueprint") or {}),
                },
            }
        )

    vertical_items.sort(key=lambda item: (-item["businesses_count"], item["vertical_key"]))

    shared_modules = []
    for mod in cat_shared_mods:
        mod_active = (mod.status or "active") == "active"
        mod_features = list(mod.features or [])
        active_feature_labels = [
            _feature_pill_label(f)
            for f in mod_features
            if _feature_pill_label(f)
            and mod_active
            and bool(f.get("is_active", True) if isinstance(f, dict) else True)
        ]
        shared_modules.append(
            {
                "key": mod.slug,
                "label": mod.title,
                "group": "Shared",
                "owner": "shared",
                "status": mod.status,
                "tier": mod.tier or "extra",
                "features": active_feature_labels,
                "feature_items": [
                    {
                        **(f if isinstance(f, dict) else {"title": str(f), "slug": str(f), "key": str(f)}),
                        "is_active": bool(f.get("is_active", True) if isinstance(f, dict) else True),
                        "status": "active" if (not isinstance(f, dict) or bool(f.get("is_active", True))) else "inactive",
                        "effective_active": mod_active and (not isinstance(f, dict) or bool(f.get("is_active", True))),
                    }
                    for f in mod_features
                ],
                "enabled_businesses_count": module_enabled_counts.get(mod.slug, 0),
            }
        )

    return {
        "postgres": pg_status,
        "summary": {
            "total_verticals_in_db": len(cat_v_rows),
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
