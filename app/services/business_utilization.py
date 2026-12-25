"""Unified per-business and per-vertical utilization tracker across PG, MongoDB, Domains, Knowledge, Jobs & Credits.

Serves as the single authoritative utilization source for:
- Business API Source (`/platform/utilization`, `/api/platform/utilization`)
- Kalp Platform Console (`:5180`)
- Kalp OS AI Control Center (`:3005`, `/api/usage/tenants` & `/home`)
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
import logging
import time
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    AuditEventModel,
    BusinessAllocationModel,
    BusinessLifecycleModel,
    CommercialAccountModel,
    CreditWalletModel,
    KnowledgeDocumentModel,
    KnowledgeSourceModel,
    KnowledgeSpaceModel,
    OperationalJobModel,
    TenantModel,
    TenantWebsiteDomainModel,
)
from app.db.mongo import get_mongo_client, get_runtime_mongo_database

logger = logging.getLogger("business_utilization")

DEFAULT_MONTHLY_LIMITS = {
    "workflow_runs": 100,
    "website_generations": 25,
    "training_files": 250,
}

_MONGO_STATS_CACHE: dict[str, tuple[float, dict[str, dict[str, int]]]] = {}
_MONGO_CACHE_TTL_SEC = 60.0

_PRESET_LIMIT_MULTIPLIER = {
    "starter": 1,
    "light": 1,
    "normal": 1,
    "standard": 1,
    "growth": 3,
    "pro": 5,
    "scale": 10,
    "enterprise": 25,
}


def _normalize_verticals(vertical_packs: str | None, business_type: str | None = None) -> list[str]:
    raw = str(vertical_packs or business_type or "").strip()
    if not raw:
        return ["general"]
    parts = [p.strip().lower().replace("-", "_").replace(" ", "_") for p in raw.replace(",", " ").split() if p.strip()]
    normalized: list[str] = []
    for part in parts:
        mapped = "commerce" if part == "ecommerce" else ("cms" if part == "portfolio" else part)
        if mapped not in normalized:
            normalized.append(mapped)
    return normalized or ["general"]


def _metric_summary(used: int, limit: int) -> dict[str, Any]:
    is_unlimited = limit <= 0
    remaining = None if is_unlimited else max(limit - used, 0)
    pct = 0.0 if is_unlimited or limit <= 0 else round(min((used / limit) * 100.0, 100.0), 1)
    return {
        "used": int(used),
        "limit": int(limit),
        "remaining": remaining,
        "percent_used": pct,
        "is_unlimited": is_unlimited,
    }


def _parse_period_bounds(period: str | None) -> tuple[str, datetime, datetime]:
    now = datetime.now(UTC)
    label = f"{now.year}-{now.month:02d}"
    start = datetime(now.year, now.month, 1, tzinfo=UTC)
    if period and len(period.strip()) == 7 and "-" in period:
        try:
            year_s, month_s = period.strip().split("-", 1)
            year_i, month_i = int(year_s), int(month_s)
            if 2020 <= year_i <= 2100 and 1 <= month_i <= 12:
                start = datetime(year_i, month_i, 1, tzinfo=UTC)
                label = f"{year_i}-{month_i:02d}"
        except Exception:
            pass
    if start.month == 12:
        end = datetime(start.year + 1, 1, 1, tzinfo=UTC)
    else:
        end = datetime(start.year, start.month + 1, 1, tzinfo=UTC)
    return label, start, end


def save_tenant_usage_limits(
    settings: Settings,
    *,
    tenant_slug: str,
    workflow_runs: int | None = None,
    website_generations: int | None = None,
    training_files: int | None = None,
    updated_by: str = "system",
) -> dict[str, Any]:
    mongo_db = get_runtime_mongo_database(settings, database_name=settings.runtime_mongo_db or "kalp_master")
    update_fields: dict[str, Any] = {
        "tenant_slug": tenant_slug,
        "updated_by": updated_by,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    if workflow_runs is not None and workflow_runs >= 0:
        update_fields["workflow_runs"] = int(workflow_runs)
    if website_generations is not None and website_generations >= 0:
        update_fields["website_generations"] = int(website_generations)
    if training_files is not None and training_files >= 0:
        update_fields["training_files"] = int(training_files)

    mongo_db["ai_tenant_usage_limits"].update_one(
        {"tenant_slug": tenant_slug},
        {"$set": update_fields},
        upsert=True,
    )
    return update_fields


def compute_business_utilization(
    db: Session,
    settings: Settings,
    *,
    query: str | None = None,
    vertical: str | None = None,
    tenant_id_filter: str | None = None,
    period: str | None = None,
    limit: int = 250,
    skip: int = 0,
) -> dict[str, Any]:
    period_label, period_start, period_end = _parse_period_bounds(period)

    stmt = select(TenantModel)
    if tenant_id_filter:
        stmt = stmt.where(TenantModel.id == tenant_id_filter)
    if query and query.strip():
        needle = query.strip()
        stmt = stmt.where(
            or_(
                TenantModel.display_name.icontains(needle, autoescape=True),
                TenantModel.slug.icontains(needle, autoescape=True),
            )
        )

    all_tenants = db.scalars(stmt.order_by(TenantModel.created_at.desc())).all()
    if vertical and vertical.strip():
        v_needle = vertical.strip().lower().replace("-", "_").replace(" ", "_")
        if v_needle == "ecommerce":
            v_needle = "commerce"
        elif v_needle == "portfolio":
            v_needle = "cms"
        all_tenants = [
            t for t in all_tenants
            if v_needle in _normalize_verticals(t.vertical_packs, t.business_type)
        ]

    total = len(all_tenants)
    tenants = all_tenants[skip : skip + limit]
    tenant_ids = [t.id for t in tenants]
    slugs = [t.slug for t in tenants]

    allocations: dict[str, BusinessAllocationModel] = {}
    lifecycles: dict[str, str] = {}
    domains_count: dict[str, int] = {}
    primary_domains: dict[str, str] = {}
    jobs_count: dict[str, int] = {}
    audit_counts: dict[str, int] = {}
    knowledge_sources: dict[str, int] = {}
    knowledge_docs: dict[str, int] = {}
    wallets: dict[str, dict[str, int]] = {}
    custom_limits: dict[str, dict[str, int]] = {}
    mongo_metrics: dict[str, dict[str, int]] = {}

    if tenant_ids:
        for alloc in db.scalars(select(BusinessAllocationModel).where(BusinessAllocationModel.tenant_id.in_(tenant_ids))).all():
            allocations[alloc.tenant_id] = alloc

        for lc in db.scalars(select(BusinessLifecycleModel).where(BusinessLifecycleModel.tenant_id.in_(tenant_ids))).all():
            lifecycles[lc.tenant_id] = lc.status

        for d in db.scalars(
            select(TenantWebsiteDomainModel).where(
                TenantWebsiteDomainModel.tenant_id.in_(tenant_ids),
                TenantWebsiteDomainModel.active.is_(True),
            )
        ).all():
            domains_count[d.tenant_id] = domains_count.get(d.tenant_id, 0) + 1
            if d.is_primary or d.tenant_id not in primary_domains:
                primary_domains[d.tenant_id] = d.host

        for t_id, cnt in db.execute(
            select(OperationalJobModel.tenant_id, func.count(OperationalJobModel.id))
            .where(OperationalJobModel.tenant_id.in_(tenant_ids))
            .group_by(OperationalJobModel.tenant_id)
        ).all():
            if t_id:
                jobs_count[str(t_id)] = int(cnt or 0)

        for t_id, cnt in db.execute(
            select(AuditEventModel.tenant_id, func.count(AuditEventModel.id))
            .where(
                AuditEventModel.tenant_id.in_(tenant_ids),
                AuditEventModel.created_at >= period_start,
                AuditEventModel.created_at < period_end,
            )
            .group_by(AuditEventModel.tenant_id)
        ).all():
            if t_id:
                audit_counts[str(t_id)] = int(cnt or 0)

        for t_id, cnt in db.execute(
            select(KnowledgeSpaceModel.tenant_id, func.count(KnowledgeSourceModel.id))
            .join(KnowledgeSourceModel, KnowledgeSourceModel.space_id == KnowledgeSpaceModel.id)
            .where(KnowledgeSpaceModel.tenant_id.in_(tenant_ids))
            .group_by(KnowledgeSpaceModel.tenant_id)
        ).all():
            if t_id:
                knowledge_sources[str(t_id)] = int(cnt or 0)

        for t_id, cnt in db.execute(
            select(KnowledgeSpaceModel.tenant_id, func.count(KnowledgeDocumentModel.id))
            .join(KnowledgeDocumentModel, KnowledgeDocumentModel.space_id == KnowledgeSpaceModel.id)
            .where(KnowledgeSpaceModel.tenant_id.in_(tenant_ids))
            .group_by(KnowledgeSpaceModel.tenant_id)
        ).all():
            if t_id:
                knowledge_docs[str(t_id)] = int(cnt or 0)

        for owner_id, avail, consumed, granted in db.execute(
            select(
                CommercialAccountModel.owner_id,
                CreditWalletModel.available_balance,
                CreditWalletModel.lifetime_consumed,
                CreditWalletModel.lifetime_granted,
            )
            .join(CreditWalletModel, CreditWalletModel.account_id == CommercialAccountModel.id)
            .where(
                CommercialAccountModel.owner_type == "business",
                CommercialAccountModel.owner_id.in_(tenant_ids),
            )
        ).all():
            wallets[str(owner_id)] = {
                "available": int(avail or 0),
                "consumed": int(consumed or 0),
                "granted": int(granted or 0),
            }

        try:
            client = get_mongo_client(settings.runtime_mongo_url)
            master_db = client[settings.runtime_mongo_db or "kalp_master"]
            for doc in master_db["ai_tenant_usage_limits"].find({"tenant_slug": {"$in": slugs}}):
                custom_limits[str(doc.get("tenant_slug") or "")] = {
                    k: int(doc[k]) for k in ("workflow_runs", "website_generations", "training_files") if k in doc
                }

            existing_dbs = set(client.list_database_names())
            needed_dbs = []
            seen_db_keys: set[str] = set()
            now_mono = time.monotonic()
            for t in tenants:
                db_key = (t.mongo_db_name or f"kp_{t.slug.replace('-', '_')}").strip()
                if db_key in existing_dbs and db_key not in seen_db_keys:
                    seen_db_keys.add(db_key)
                    cached = _MONGO_STATS_CACHE.get(db_key)
                    if cached and (now_mono - cached[0]) < _MONGO_CACHE_TTL_SEC:
                        mongo_metrics[db_key] = cached[1]["val"]
                    else:
                        needed_dbs.append(db_key)

            def _probe_db(db_key: str) -> tuple[str, dict[str, int]]:
                try:
                    mdb = client[db_key]
                    stats = mdb.command("dbStats")
                    return db_key, {
                        "collections": int(stats.get("collections") or 0),
                        "documents": int(stats.get("objects") or 0),
                        "size_bytes": int(stats.get("dataSize") or stats.get("storageSize") or 0),
                    }
                except Exception:
                    return db_key, {"collections": 0, "documents": 0, "size_bytes": 0}

            if needed_dbs:
                with ThreadPoolExecutor(max_workers=min(8, len(needed_dbs))) as pool:
                    futures = [pool.submit(_probe_db, dk) for dk in needed_dbs]
                    for fut in as_completed(futures):
                        dk, vals = fut.result()
                        mongo_metrics[dk] = vals
                        _MONGO_STATS_CACHE[dk] = (now_mono, {"val": vals})
        except Exception as exc:
            logger.warning("Mongo utilization probe failed cleanly: %s", exc)

    items: list[dict[str, Any]] = []
    vertical_rollup: dict[str, dict[str, Any]] = {}

    for t in tenants:
        alloc = allocations.get(t.id)
        verticals = _normalize_verticals(
            alloc.primary_vertical if alloc and alloc.primary_vertical else t.vertical_packs,
            t.business_type,
        )
        primary_vertical = verticals[0]
        enabled_modules = (
            [k for k, v in (alloc.modules_json or {}).items() if v is True]
            if alloc else list(t.feature_flags or [])
        )
        preset = (alloc.usage_preset if alloc else "normal") or "normal"
        mult = _PRESET_LIMIT_MULTIPLIER.get(preset.lower(), 1)
        saved_lim = custom_limits.get(t.slug, {})
        quotas = (alloc.quotas_json or {}) if alloc else {}

        limit_workflows = int(saved_lim.get("workflow_runs") or quotas.get("workflow_runs") or DEFAULT_MONTHLY_LIMITS["workflow_runs"] * mult)
        limit_websites = int(saved_lim.get("website_generations") or quotas.get("website_generations") or DEFAULT_MONTHLY_LIMITS["website_generations"] * mult)
        limit_training = int(saved_lim.get("training_files") or quotas.get("training_files") or DEFAULT_MONTHLY_LIMITS["training_files"] * mult)

        db_key = (t.mongo_db_name or f"kp_{t.slug.replace('-', '_')}").strip()
        m_stats = mongo_metrics.get(db_key, {"collections": 0, "documents": 0, "size_bytes": 0})
        dom_cnt = domains_count.get(t.id, 0)
        jobs_cnt = jobs_count.get(t.id, 0)
        aud_cnt = audit_counts.get(t.id, 0)
        ks_cnt = knowledge_sources.get(t.id, 0)
        kd_cnt = knowledge_docs.get(t.id, 0)
        wallet = wallets.get(t.id, {"available": 0, "consumed": 0, "granted": 0})

        workflow_used = jobs_cnt + aud_cnt
        website_used = dom_cnt
        training_used = ks_cnt + kd_cnt

        # Composite 0-100 health/utilization score measuring real footprint across infra, DB, domains & AI.
        score = min(
            100,
            (20 if dom_cnt > 0 else 0)
            + (20 if m_stats["documents"] > 0 else (10 if m_stats["collections"] > 0 else 0))
            + (20 if training_used > 0 else 0)
            + min(20, len(enabled_modules) * 4)
            + min(20, aud_cnt * 2 + wallet["consumed"]),
        )

        entry = {
            "_id": t.id,
            "tenant_id": t.slug,
            "business_id": t.id,
            "company_name": t.display_name,
            "admin_email": t.admin_email or "",
            "vertical": primary_vertical,
            "vertical_packs": t.vertical_packs,
            "verticals": verticals,
            "status": lifecycles.get(t.id, "active"),
            "usage_preset": preset,
            "primary_domain": primary_domains.get(t.id),
            "domains_count": dom_cnt,
            "enabled_modules_count": len(enabled_modules),
            "mongo_db_name": t.mongo_db_name or db_key,
            "db_collections_count": m_stats["collections"],
            "db_documents_count": m_stats["documents"],
            "db_size_bytes": m_stats["size_bytes"],
            "knowledge_sources_count": ks_cnt,
            "knowledge_docs_count": kd_cnt,
            "operational_jobs_count": jobs_cnt,
            "audit_events_count": aud_cnt,
            "credits_available": wallet["available"],
            "credits_consumed": wallet["consumed"],
            "credits_granted": wallet["granted"],
            "utilization_score": score,
            # Legacy flat fields preserved for compatibility
            "workflow_runs": workflow_used,
            "websites": website_used,
            "usage": {
                "period": period_label,
                "metrics": {
                    "workflow_runs": _metric_summary(workflow_used, limit_workflows),
                    "website_generations": _metric_summary(website_used, limit_websites),
                    "training_files": _metric_summary(training_used, limit_training),
                },
            },
            "api_source": "kalp-business-api",
        }
        items.append(entry)

        vr = vertical_rollup.setdefault(
            primary_vertical,
            {
                "vertical": primary_vertical,
                "businesses_count": 0,
                "active_domains": 0,
                "db_documents": 0,
                "db_size_bytes": 0,
                "training_files": 0,
                "audit_events": 0,
                "credits_consumed": 0,
                "_score_sum": 0,
            },
        )
        vr["businesses_count"] += 1
        vr["active_domains"] += dom_cnt
        vr["db_documents"] += m_stats["documents"]
        vr["db_size_bytes"] += m_stats["size_bytes"]
        vr["training_files"] += training_used
        vr["audit_events"] += aud_cnt
        vr["credits_consumed"] += wallet["consumed"]
        vr["_score_sum"] += score

    vertical_summary = []
    for vr in sorted(vertical_rollup.values(), key=lambda x: (-x["businesses_count"], x["vertical"])):
        cnt = vr["businesses_count"] or 1
        avg_score = round(vr.pop("_score_sum") / cnt, 1)
        vr["avg_utilization_score"] = avg_score
        vertical_summary.append(vr)

    totals = {
        "businesses": total,
        "verticals": len(vertical_summary),
        "active_domains": sum(i["domains_count"] for i in items),
        "db_documents": sum(i["db_documents_count"] for i in items),
        "db_size_bytes": sum(i["db_size_bytes"] for i in items),
        "training_files": sum(i["knowledge_sources_count"] + i["knowledge_docs_count"] for i in items),
        "audit_events": sum(i["audit_events_count"] for i in items),
        "credits_consumed": sum(i["credits_consumed"] for i in items),
    }

    return {
        "period": period_label,
        "total": total,
        "totals": totals,
        "vertical_summary": vertical_summary,
        "items": items,
        "source": "kalp-business-api",
        "generated_at": datetime.now(UTC).isoformat(),
    }
