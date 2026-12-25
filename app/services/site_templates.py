from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.core.config import Settings


SITE_TEMPLATE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "key": "kalp-cms-v1",
        "vertical": "cms",
        "family": "kalp-cms",
        "version": "1.0.0",
        "source": "kalp-admin/website-templates/cms",
        "readiness": "integration_starter",
        "knowledgeSpaceKey": "standard-cms",
        "contractRefs": ["kalpcore.vertical-sites.page-contract-v2"],
        "features": ["pages", "menus", "seo", "forms", "media", "localization"],
    },
    {
        "key": "kalp-ecommerce-v2",
        "vertical": "ecommerce",
        "family": "kalp-ecommerce",
        "version": "2.1.0",
        "source": "kalp-admin/website-templates/ecommerce",
        "readiness": "catalog_pilot",
        "knowledgeSpaceKey": "standard-ecommerce",
        "contractRefs": [
            "kalpcore.vertical-sites.ecommerce-v2",
            "kalpcore.vertical-sites.page-contract-v2",
            "kalpcore.onboarding.website-output-v2",
        ],
        "features": [
            "catalog",
            "product-detail",
            "cms-pages",
            "pricing",
            "component-registry",
            "database-first-pages",
            "governed-publication",
            "search",
            "categories",
            "collections",
            "consent-preferences",
            "transaction-routes-gated",
            "localization",
        ],
    },
)


def normalize_site_vertical(value: object) -> str:
    candidates = value if isinstance(value, list) else [value]
    normalized = {str(item).strip().lower() for item in candidates if item}
    return "ecommerce" if normalized.intersection({"commerce", "ecommerce"}) else "cms"


def get_site_template(vertical: object) -> dict[str, Any]:
    normalized = normalize_site_vertical(vertical)
    return dict(next(item for item in SITE_TEMPLATE_CATALOG if item["vertical"] == normalized))


def resolve_github_template(settings: Settings, *, vertical: object) -> dict[str, str | None]:
    normalized = normalize_site_vertical(vertical)
    if normalized == "ecommerce":
        owner = settings.github_ecommerce_template_owner or settings.github_template_owner
        repo = settings.github_ecommerce_template_repo or settings.github_template_repo
    else:
        owner = settings.github_cms_template_owner or settings.github_template_owner
        repo = settings.github_cms_template_repo or settings.github_template_repo
    return {"owner": owner, "repo": repo}


def build_template_assignment(
    settings: Settings,
    *,
    tenant_slug: str,
    vertical: object,
    now: datetime | None = None,
) -> dict[str, Any]:
    template = get_site_template(vertical)
    resolved_at = now or datetime.now(UTC)
    github = resolve_github_template(settings, vertical=template["vertical"])
    return {
        "tenantSlug": tenant_slug,
        "vertical": template["vertical"],
        "templateKey": template["key"],
        "templateFamily": template["family"],
        "templateVersion": template["version"],
        "source": template["source"],
        "readiness": template["readiness"],
        "knowledgeSpaceKey": template["knowledgeSpaceKey"],
        "contractRefs": template["contractRefs"],
        "githubTemplate": github,
        "status": "ready" if github["owner"] and github["repo"] else "configuration_required",
        "scaffoldCommand": (
            f"node scripts/scaffold-business-website.mjs {template['vertical']} {tenant_slug}"
        ),
        "updatedAt": resolved_at,
    }


def upsert_template_assignment(database, assignment: dict[str, Any]) -> dict[str, Any]:
    now = assignment["updatedAt"]
    database["website_template_assignments"].update_one(
        {"tenantSlug": assignment["tenantSlug"]},
        {"$set": assignment, "$setOnInsert": {"createdAt": now}},
        upsert=True,
    )
    return assignment


def template_lineage(
    settings: Settings,
    assignment: dict[str, Any] | None,
    *,
    vertical: object | None = None,
) -> dict[str, Any]:
    template = get_site_template((assignment or {}).get("vertical") or vertical)
    configured_github = (assignment or {}).get("githubTemplate")
    github = resolve_github_template(settings, vertical=template["vertical"])
    if (
        isinstance(configured_github, dict)
        and configured_github.get("owner")
        and configured_github.get("repo")
    ):
        github = configured_github
    return {
        "key": (assignment or {}).get("templateKey") or template["key"],
        "family": (assignment or {}).get("templateFamily") or template["family"],
        "version": (assignment or {}).get("templateVersion") or template["version"],
        "vertical": (assignment or {}).get("vertical") or template["vertical"],
        "source": (assignment or {}).get("source") or template["source"],
        "readiness": (assignment or {}).get("readiness") or template["readiness"],
        "knowledgeSpaceKey": (assignment or {}).get("knowledgeSpaceKey") or template["knowledgeSpaceKey"],
        "contractRefs": (assignment or {}).get("contractRefs") or template["contractRefs"],
        "github": {"owner": github.get("owner"), "repo": github.get("repo")},
    }
