from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    AgencyModel,
    AuditEventModel,
    HealthObservationModel,
    KnowledgeSourceModel,
    KnowledgeSpaceModel,
    KnowledgeWorkItemModel,
    OperationalIncidentModel,
    OperationalJobModel,
    OperationalResourceModel,
    OutboxEventModel,
    PlatformConfigurationModel,
    ScopeMembershipModel,
    SyncCheckpointModel,
    SyncConnectionModel,
    SyncRunModel,
    TenantModel,
    UserModel,
    WebsiteInstallationModel,
    WebsiteReleaseModel,
    WebsiteUpgradeRunModel,
)
from app.services import operations
from app.services.platform_configuration import (
    admin_experience_activation_gate,
    list_platform_configuration,
)


STATUS_VOCABULARY = {
    "verified_live": "A current request or fresh observation verified the dependency.",
    "verified_evidence": "A persisted, still-valid certification verified the capability.",
    "configured_unverified": "Configuration exists, but this response did not contact the dependency.",
    "development_fallback": "A local/development substitute is active instead of the production dependency.",
    "degraded": "The latest evidence reports a failure or partial availability.",
    "stale": "Evidence exists but is past its validity window.",
    "missing": "Required configuration or evidence is absent.",
    "unavailable": "No current evidence is available.",
    "sample": "Demonstration-only data; never release evidence.",
}

CORE_ACTIVATION_KEYS = (
    "KALPZERO_RUNTIME_MONGO_URL",
    "KALPZERO_OPS_REDIS_URL",
    "KALPZERO_PUBLIC_WEB_URL",
    "KALPZERO_PUBLIC_API_URL",
    "KALP_INTELLIGENCE_API_URL",
)
EXTERNAL_PREREQUISITE_KEYS = (
    "KALPZERO_GITHUB_TOKEN",
    "KALPZERO_GITHUB_REPO_OWNER",
    "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_OWNER",
    "KALPZERO_GITHUB_ECOMMERCE_TEMPLATE_REPO",
    "KALPZERO_WEBSITE_ACME_EMAIL",
)


def _count(db: Session, model: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


def _database_dialect(db: Session) -> str:
    bind = db.get_bind()
    return str(bind.dialect.name if bind is not None else "unknown")


def _resource_status(
    resources: list[dict[str, Any]],
    *service_markers: str,
) -> tuple[str, str]:
    normalized_markers = tuple(marker.lower() for marker in service_markers)
    candidates = [
        item
        for item in resources
        if any(
            marker in " ".join(
                str(item.get(key) or "").lower()
                for key in ("resourceKey", "name", "service", "resourceType")
            )
            for marker in normalized_markers
        )
    ]
    if not candidates:
        return "unavailable", "No Operations observation has been published."

    health = candidates[0].get("health") or {}
    if not health:
        return "configured_unverified", "Resource is registered without health evidence."
    if not health.get("fresh"):
        return "stale", "The latest Operations observation has expired."
    reported = str(health.get("status") or "unknown").lower()
    if reported == "healthy":
        return "verified_live", "Fresh Operations evidence reports healthy."
    if reported in {"degraded", "unhealthy", "stopped"}:
        return "degraded", f"Fresh Operations evidence reports {reported}."
    return "configured_unverified", f"Operations reported {reported}; live readiness is not proven."


def _configuration_summary(db: Session, settings: Settings) -> dict[str, Any]:
    payload = list_platform_configuration(db, settings)
    items = list(payload["items"])
    counts = {
        "active": sum(item["activationStatus"] == "active" for item in items),
        "restartRequired": sum(item["activationStatus"] == "restart_required" for item in items),
        "missing": sum(item["activationStatus"] == "missing" for item in items),
        "validated": sum(item["validationStatus"] == "valid" for item in items),
        "validationRequired": sum(item["validationStatus"] != "valid" for item in items),
        "liveVerified": sum(item["liveVerificationStatus"] == "verified" for item in items),
    }
    safe_items = [
        {
            "key": item["key"],
            "owner": item["owner"],
            "purpose": item["purpose"],
            "requiredFor": item["requiredFor"],
            "sensitive": item["sensitive"],
            "savedStatus": item["savedStatus"],
            "activationStatus": item["activationStatus"],
            "version": item["version"],
            "updatedAt": item["updatedAt"],
            "validationMode": item["validationMode"],
            "validationStatus": item["validationStatus"],
            "validationMessage": item["validationMessage"],
            "validationSource": item["validationSource"],
            "validatedAt": item["validatedAt"],
            "liveVerificationStatus": item["liveVerificationStatus"],
            "dependencies": item["dependencies"],
            "resolutionPath": item["resolutionPath"],
        }
        for item in items
    ]

    def matrix_entry(item: dict[str, Any], *, scope: str) -> dict[str, Any]:
        if item["activationStatus"] == "missing":
            state = "missing"
            blocker = "Save and validate the required value."
        elif item["activationStatus"] == "restart_required":
            state = "restart_required"
            blocker = "Activate the validated saved revision through Operations."
        elif item["validationStatus"] != "valid":
            state = "validation_required"
            blocker = "Validate the active value and record sanitized evidence."
        elif item["liveVerificationStatus"] == "verified":
            state = "live_verified"
            blocker = None
        else:
            state = "activated_unverified"
            blocker = "Run the active dependency check and record current evidence."
        return {
            "key": item["key"],
            "scope": scope,
            "state": state,
            "saved": item["savedStatus"] == "saved",
            "validated": item["validationStatus"] == "valid",
            "activated": item["activationStatus"] == "active",
            "restartRequired": item["activationStatus"] == "restart_required",
            "liveVerified": item["liveVerificationStatus"] == "verified",
            "blocker": blocker,
            "resolutionPath": item["resolutionPath"],
        }

    by_key = {item["key"]: item for item in safe_items}
    activation_matrix = [
        matrix_entry(by_key[key], scope="assignment_core")
        for key in CORE_ACTIVATION_KEYS
    ] + [
        matrix_entry(by_key[key], scope="external_prerequisite")
        for key in EXTERNAL_PREREQUISITE_KEYS
    ]
    return {
        "counts": counts,
        "items": safe_items,
        "activationMatrix": activation_matrix,
        "assignmentReadiness": admin_experience_activation_gate(db, settings),
        "activationPolicy": payload["activationPolicy"],
    }


def _postgres_inventory(db: Session) -> list[dict[str, Any]]:
    groups: list[tuple[str, str, list[tuple[str, Any]]]] = [
        (
            "Identity and tenancy",
            "Platform scope, ownership and tenant boundaries.",
            [
                ("users", UserModel),
                ("agencies", AgencyModel),
                ("tenants", TenantModel),
                ("scope_memberships", ScopeMembershipModel),
            ],
        ),
        (
            "Website lifecycle",
            "Immutable release, installation and upgrade authority.",
            [
                ("website_releases", WebsiteReleaseModel),
                ("website_installations", WebsiteInstallationModel),
                ("website_upgrade_runs", WebsiteUpgradeRunModel),
            ],
        ),
        (
            "Operations and evidence",
            "Health, incidents, jobs and human/system audit evidence.",
            [
                ("operational_resources", OperationalResourceModel),
                ("health_observations", HealthObservationModel),
                ("operational_incidents", OperationalIncidentModel),
                ("operational_jobs", OperationalJobModel),
                ("audit_events", AuditEventModel),
            ],
        ),
        (
            "Synchronization",
            "Connections, runs, checkpoints and durable worker hand-offs.",
            [
                ("sync_connections", SyncConnectionModel),
                ("sync_runs", SyncRunModel),
                ("sync_checkpoints", SyncCheckpointModel),
                ("outbox_events", OutboxEventModel),
            ],
        ),
        (
            "Knowledge and configuration",
            "Knowledge registry plus encrypted platform configuration metadata.",
            [
                ("knowledge_spaces", KnowledgeSpaceModel),
                ("knowledge_sources", KnowledgeSourceModel),
                ("knowledge_work_items", KnowledgeWorkItemModel),
                ("platform_configuration", PlatformConfigurationModel),
            ],
        ),
    ]
    return [
        {
            "domain": domain,
            "purpose": purpose,
            "resources": [
                {"name": name, "records": _count(db, model)}
                for name, model in resources
            ],
            "evidence": "live_control_database_count",
        }
        for domain, purpose, resources in groups
    ]


def _mongo_inventory() -> list[dict[str, Any]]:
    groups = [
        (
            "Business and website",
            ["business_blueprints_v2", "business_info", "brand_settings", "localisation_settings"],
        ),
        (
            "KCP pages and navigation",
            ["pages", "page_sections_v2", "page_revisions", "menus", "header", "footer"],
        ),
        (
            "Commerce catalog",
            ["products", "product_variants", "categories", "collections", "attribute_sets"],
        ),
        (
            "Content and engagement",
            ["forms", "form_submissions", "blogs", "projects", "media"],
        ),
    ]
    return [
        {
            "domain": domain,
            "resources": [{"name": name} for name in resources],
            "evidence": "declared_contract_only",
            "note": "Presence and record counts require a tenant-scoped Mongo observation.",
        }
        for domain, resources in groups
    ]


def _sample_pipeline() -> dict[str, Any]:
    return {
        "status": "sample",
        "label": "Illustrative Studio-to-storefront certification",
        "warning": "This scenario is UI demonstration data and cannot approve a release.",
        "stages": [
            {"key": "contract", "label": "Schema contract", "status": "sample", "detail": "Page Section V2 validated"},
            {"key": "api", "label": "API integration", "status": "sample", "detail": "Read/write round trip completed"},
            {"key": "studio", "label": "Studio render", "status": "sample", "detail": "Immutable revision rendered"},
            {"key": "responsive", "label": "Responsive QA", "status": "sample", "detail": "390 / 768 / 1440"},
            {"key": "storefront", "label": "Storefront parity", "status": "sample", "detail": "Pinned renderer matched"},
            {"key": "approval", "label": "Release approval", "status": "sample", "detail": "Awaiting governed approval"},
        ],
    }


def build_platform_readiness(
    db: Session,
    settings: Settings,
    *,
    include_sample: bool,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    resources = operations.visible_resources(db)
    configuration = _configuration_summary(db, settings)
    dialect = _database_dialect(db)
    latest_certifications = operations.kcp_certification_history(
        db,
        environment="non-production",
        limit=1,
    )
    latest_certification = latest_certifications[0] if latest_certifications else None

    intelligence_status, intelligence_detail = _resource_status(
        resources,
        "kalp-intelligence",
        "intelligence",
        "kalpbodh",
    )
    operations_status, operations_detail = _resource_status(
        resources,
        "kalp-operations",
        "operations",
    )

    postgres_status = "verified_live" if dialect == "postgresql" else "development_fallback"
    mongo_configured = bool(settings.runtime_mongo_url) and settings.runtime_doc_store_mode == "mongo"
    redis_configured = settings.ops_redis_url.startswith(("redis://", "rediss://"))
    ai_configured = bool(settings.openai_api_key)

    if latest_certification is None:
        certification_status = "missing"
        certification_detail = "No persisted KCP browser certification exists."
    elif latest_certification.get("fresh"):
        certification_status = "verified_evidence"
        certification_detail = "The latest persisted KCP certification is still valid."
    else:
        certification_status = "stale"
        certification_detail = "The latest persisted KCP certification has expired."

    graph_nodes = [
        {"id": "admin", "label": "Kalp Admin", "kind": "surface", "status": "verified_live", "detail": "This authenticated readiness request was served."},
        {"id": "business-core", "label": "Business Core API", "kind": "service", "status": "verified_live", "detail": "Authenticated API and control database query completed."},
        {"id": "postgres", "label": "PostgreSQL control plane", "kind": "database", "status": postgres_status, "detail": f"Active SQL dialect: {dialect}."},
        {"id": "mongo", "label": "Tenant MongoDB", "kind": "database", "status": "configured_unverified" if mongo_configured else "missing", "detail": "Configured; requires tenant-scoped observation." if mongo_configured else "Runtime document store is not configured for MongoDB."},
        {"id": "operations", "label": "Kalp Operations", "kind": "service", "status": operations_status, "detail": operations_detail},
        {"id": "intelligence", "label": "Kalp Intelligence", "kind": "service", "status": intelligence_status if settings.intelligence_api_url else "missing", "detail": intelligence_detail if settings.intelligence_api_url else "Intelligence endpoint is missing."},
        {"id": "openai", "label": "OpenAI provider", "kind": "provider", "status": "configured_unverified" if ai_configured else "missing", "detail": "Credential is configured; no provider request was made." if ai_configured else "Provider credential is missing."},
        {"id": "redis", "label": "Redis coordination", "kind": "database", "status": "configured_unverified" if redis_configured else "missing", "detail": "Connection is configured; no ping was made." if redis_configured else "Redis connection is missing."},
        {"id": "kcp", "label": "KCP renderer release", "kind": "release", "status": certification_status, "detail": certification_detail},
        {"id": "studio", "label": "Kalp Studio", "kind": "surface", "status": certification_status, "detail": "Studio readiness follows persisted KCP certification evidence."},
        {"id": "storefront", "label": "Storefront runtime", "kind": "surface", "status": certification_status, "detail": "Storefront parity follows persisted KCP certification evidence."},
    ]
    graph_edges = [
        {"from": "admin", "to": "business-core", "label": "authenticated API"},
        {"from": "business-core", "to": "postgres", "label": "control-plane authority"},
        {"from": "business-core", "to": "mongo", "label": "tenant documents"},
        {"from": "business-core", "to": "operations", "label": "jobs and evidence"},
        {"from": "business-core", "to": "intelligence", "label": "governed AI"},
        {"from": "intelligence", "to": "openai", "label": "provider"},
        {"from": "operations", "to": "redis", "label": "queue and coordination"},
        {"from": "studio", "to": "kcp", "label": "immutable renderer pin"},
        {"from": "kcp", "to": "storefront", "label": "shared renderer"},
        {"from": "operations", "to": "kcp", "label": "certification evidence"},
    ]

    recommendations = []
    if postgres_status != "verified_live":
        recommendations.append({"priority": "P0", "owner": "DevOps + DBA", "action": "Run the readiness contract against production-equivalent PostgreSQL; the current database is a development fallback."})
    if certification_status != "verified_evidence":
        recommendations.append({"priority": "P0", "owner": "Release Engineering", "action": "Run and persist authenticated Studio/storefront Playwright certification at 390, 768 and 1440px."})
    if intelligence_status != "verified_live":
        recommendations.append({"priority": "P1", "owner": "Kalp Companion", "action": "Publish a sanitized Intelligence health observation through Operations."})
    if configuration["counts"]["missing"]:
        recommendations.append({"priority": "P1", "owner": "Platform admin + DevOps", "action": f"Resolve {configuration['counts']['missing']} missing managed configuration values, then activate through Operations."})
    if configuration["counts"]["validationRequired"]:
        recommendations.append({"priority": "P1", "owner": "Platform admin + DevOps", "action": f"Validate {configuration['counts']['validationRequired']} managed dependencies. Values may be entered in any order, but readiness remains blocked until validation passes."})

    return {
        "contractVersion": "1.1.0",
        "generatedAt": now.isoformat(),
        "scope": {"type": "platform", "id": "platform_control"},
        "evidenceBoundary": "Live claims come only from the current authenticated request, control-database queries, or fresh persisted Operations evidence.",
        "statusVocabulary": STATUS_VOCABULARY,
        "summary": {
            "verified": sum(node["status"] in {"verified_live", "verified_evidence"} for node in graph_nodes),
            "attention": sum(node["status"] in {"degraded", "stale", "missing", "unavailable"} for node in graph_nodes),
            "configuredUnverified": sum(node["status"] == "configured_unverified" for node in graph_nodes),
            "developmentFallbacks": sum(node["status"] == "development_fallback" for node in graph_nodes),
        },
        "graph": {"nodes": graph_nodes, "edges": graph_edges},
        "configuration": configuration,
        "databases": {
            "postgres": {
                "status": postgres_status,
                "dialect": dialect,
                "inventory": _postgres_inventory(db),
            },
            "mongo": {
                "status": "configured_unverified" if mongo_configured else "missing",
                "inventory": _mongo_inventory(),
            },
        },
        "pipeline": {
            "latestCertification": latest_certification,
            "jobCounts": operations.overview(db)["jobs"]["counts"],
            "sampleScenario": _sample_pipeline() if include_sample else None,
        },
        "recommendations": recommendations,
    }
