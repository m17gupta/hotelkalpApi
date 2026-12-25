"""Sanitized, tenant-scoped business data projection for AI adaptation."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import AuditEventModel, ScopeMembershipModel, UserModel
from app.db.mongo import get_runtime_mongo_database
from app.repositories import platform as platform_repository
from app.services.blueprint_v2 import BlueprintService, project_view
from app.services.business_data_audit import audit_business_data
from app.services.errors import NotFoundError


CONTRACT_VERSION = "business-data-feed/v1"
ADAPTATION_SEQUENCE = [
    "discover",
    "validate",
    "propose",
    "approve",
    "execute",
    "verify",
]


def _count(collection: Any) -> int:
    try:
        return int(collection.count_documents({}))
    except Exception:
        return len(list(collection.find({})))


def _fingerprint(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return f"sha256:{hashlib.sha256(encoded.encode()).hexdigest()}"


def build_business_data_feed(
    db: Session,
    settings: Settings,
    *,
    tenant_slug: str,
) -> dict[str, Any]:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_slug}' was not found.")

    runtime = get_runtime_mongo_database(
        settings, database_name=str(tenant.mongo_db_name)
    )
    audit = audit_business_data(db, settings, tenant_slug=tenant_slug)
    blueprint = BlueprintService(runtime).get(str(tenant.id))
    ai_blueprint = project_view(blueprint, "ai-safe") if blueprint else None

    users = int(
        db.scalar(
            select(func.count(UserModel.id)).where(
                UserModel.tenant_id == str(tenant.id)
            )
        )
        or 0
    )
    memberships = int(
        db.scalar(
            select(func.count(ScopeMembershipModel.id)).where(
                ScopeMembershipModel.scope_type == "tenant",
                ScopeMembershipModel.scope_id == str(tenant.id),
                ScopeMembershipModel.status == "active",
            )
        )
        or 0
    )
    audit_events = int(
        db.scalar(
            select(func.count(AuditEventModel.id)).where(
                AuditEventModel.tenant_id == str(tenant.id)
            )
        )
        or 0
    )

    domain_groups: dict[str, dict[str, Any]] = {}
    for domain in audit["domains"]:
        pack = str(domain.get("pack") or "core")
        group = domain_groups.setdefault(
            pack,
            {"pack": pack, "records": 0, "availableDomains": 0, "domains": []},
        )
        group["records"] += int(domain.get("count") or 0)
        group["availableDomains"] += int(bool(domain.get("available")))
        group["domains"].append(
            {
                "key": domain.get("key"),
                "label": domain.get("label"),
                "collection": domain.get("collection"),
                "count": int(domain.get("count") or 0),
                "available": bool(domain.get("available")),
                "authority": domain.get("authority"),
                "adminPath": domain.get("adminPath"),
            }
        )

    source_summary = [
        {
            "key": "control-plane",
            "authority": "PostgreSQL",
            "purpose": "Identity, tenancy, access and operational evidence",
            "status": "ready" if users and memberships else "attention",
            "records": {
                "users": users,
                "activeMemberships": memberships,
                "auditEvents": audit_events,
            },
        },
        {
            "key": "business-blueprint",
            "authority": "Business Blueprint V2",
            "purpose": "Canonical business intent, experience and vertical configuration",
            "status": "ready" if ai_blueprint else "missing",
            "records": {"documents": 1 if ai_blueprint else 0},
        },
        {
            "key": "runtime-data",
            "authority": "Tenant MongoDB",
            "purpose": "CMS, commerce, media, SEO and workspace documents",
            "status": "ready" if runtime.list_collection_names() else "missing",
            "records": {
                "collections": len(runtime.list_collection_names()),
                "documents": sum(
                    _count(runtime[name]) for name in runtime.list_collection_names()
                ),
            },
        },
    ]

    issues = [
        {
            "key": item["key"],
            "category": item["category"],
            "severity": "high" if int(item["weight"]) >= 5 else "medium",
            "summary": item["label"],
            "evidence": item["detail"],
            "target": item["target"],
            "recommendedAction": item["hint"],
            "mutationAllowed": False,
        }
        for item in audit["missing"]
    ]

    stable = {
        "contractVersion": CONTRACT_VERSION,
        "tenant": {
            "id": str(tenant.id),
            "slug": tenant.slug,
            "displayName": tenant.display_name,
            "database": tenant.mongo_db_name,
            "vertical": tenant.vertical_packs,
            "businessType": tenant.business_type,
        },
        "policy": {
            "classification": "tenant-confidential",
            "readOnly": True,
            "containsRawSecrets": False,
            "containsCustomerRecords": False,
            "mutationRequiresApproval": True,
            "tenantIsolation": "database-and-auth-scope",
        },
        "sources": source_summary,
        "blueprint": ai_blueprint,
        "domains": list(domain_groups.values()),
        "readiness": {
            "score": audit["score"],
            "maxScore": audit["maxScore"],
            "percentage": audit["percentage"],
            "grade": audit["grade"],
            "categories": audit["categories"],
        },
        "troubleshooting": {
            "issueCount": len(issues),
            "issues": issues,
        },
        "adaptation": {
            "sequence": ADAPTATION_SEQUENCE,
            "status": "ready_for_proposal" if not issues else "needs_input",
            "proposalOnly": True,
            "nextAction": (
                "Create a governed adaptation proposal"
                if not issues
                else "Resolve or explicitly waive readiness issues before proposing changes"
            ),
        },
        "adminRoutes": {
            "businessData": "/platform/business-data",
            "business": f"/business/{tenant.slug}",
            "blueprint": f"/{tenant.slug}/branding/business-dna",
            "pages": f"/{tenant.slug}/cms/pages",
            "products": f"/{tenant.slug}/commerce/products",
            "orders": f"/{tenant.slug}/commerce/orders",
            "adaptations": f"/platform/adaptations/business/{tenant.id}",
        },
    }
    return {
        **stable,
        "fingerprint": _fingerprint(stable),
        "generatedAt": datetime.now(UTC).isoformat(),
    }
