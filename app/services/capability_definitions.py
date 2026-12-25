from __future__ import annotations

import hashlib
import json
from typing import Any


COHERENCE_CONTRACT_VERSION = "1.0.0"
ALIGNED_SURFACE_STATES = {"implemented", "configured", "disabled"}


def _definition_checksum(content_type: dict[str, Any]) -> str:
    canonical_definition = {
        "kind": "content_type",
        "slug": content_type.get("slug"),
        "fields": content_type.get("fields") or [],
        "features": content_type.get("features") or {},
        "settings": content_type.get("settings") or {},
    }
    canonical_bytes = json.dumps(
        canonical_definition,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(canonical_bytes).hexdigest()}"


def content_type_coherence_projection(
    content_type: dict[str, Any],
    *,
    ecosystem_alignment: dict[str, Any],
) -> dict[str, Any]:
    """Build a read-only capability projection from the stored Content Type.

    The persisted Content Type remains authority. This projection does not
    invent configuration, mutate records, or certify runtime evidence.
    """

    slug = str(content_type.get("slug") or "").strip()
    fields = content_type.get("fields") or []
    features = content_type.get("features") or {}
    ecosystem = (content_type.get("settings") or {}).get("ecosystem") or {}
    stages = ecosystem_alignment.get("stages") or {}

    surfaces = [
        {
            "key": "schema",
            "label": "Schema",
            "status": stages.get("schema", "missing"),
            "authority": "business-core.cms.content-type.fields",
            "contract": "fields",
        },
        {
            "key": "database",
            "label": "Business data",
            "status": stages.get("database", "unverified"),
            "authority": "selected-business.runtime-database",
            "contract": "content_type + content_entry",
        },
        {
            "key": "api",
            "label": "Management API",
            "status": "implemented",
            "authority": "business-core.cms",
            "contract": "/api/cms/content-types/{slug}",
        },
        {
            "key": "admin",
            "label": "Admin",
            "status": stages.get("admin", "unverified"),
            "authority": "kalp-admin.content-types",
            "contract": "/{tenantSlug}/content-types/{slug}",
        },
        {
            "key": "access",
            "label": "Access",
            "status": "implemented",
            "authority": "business-core.authz",
            "contract": "publishing.pages.read + publishing.pages.manage",
        },
        {
            "key": "public",
            "label": "Public content",
            "status": stages.get("publicProjection", "missing"),
            "authority": "business-core.cms.public-projection",
            "contract": "/api/cms/public/{tenantSlug}/content-types/{slug}/entries",
        },
        {
            "key": "studio",
            "label": "Studio",
            "status": stages.get("studio", "missing"),
            "authority": "kalpstudio.renderer-registry",
            "contract": str(ecosystem.get("sectionTemplateKey") or "not configured"),
        },
        {
            "key": "frontend",
            "label": "Website",
            "status": stages.get("frontendRuntime", "unverified"),
            "authority": "owning-frontend-via-kalp-adapt",
            "contract": str(ecosystem.get("frontendRoute") or "not configured"),
        },
        {
            "key": "workflow",
            "label": "Workflow",
            "status": stages.get("workflow", "missing"),
            "authority": "business-core.events-and-notifications",
            "contract": str(ecosystem.get("submissionWorkflow") or "none"),
        },
        {
            "key": "seo",
            "label": "SEO",
            "status": "configured" if features.get("enableSEO") is True else "disabled",
            "authority": "business-core.seo",
            "contract": "content-type SEO adapter" if features.get("enableSEO") is True else "opt out",
        },
        {
            "key": "analytics",
            "label": "Analytics",
            "status": stages.get("analytics", "missing"),
            "authority": "kalp-analytics",
            "contract": "tenant + capability + entry attribution",
        },
        {
            "key": "adapt",
            "label": "Adapt impact",
            "status": "missing",
            "authority": "kalp-adapt",
            "contract": "capability compatibility declaration",
        },
    ]

    aligned_count = sum(
        surface["status"] in ALIGNED_SURFACE_STATES for surface in surfaces
    )
    attention = [
        {
            "surface": surface["key"],
            "status": surface["status"],
            "authority": surface["authority"],
        }
        for surface in surfaces
        if surface["status"] not in ALIGNED_SURFACE_STATES
    ]

    return {
        "contractVersion": COHERENCE_CONTRACT_VERSION,
        "projectionStatus": "DERIVED_READ_ONLY_NOT_RUNTIME_CERTIFICATION",
        "capability": {
            "key": f"content-type:{slug}",
            "kind": "content_type",
            "definitionAuthority": "business-core.cms.content-type",
            "tenantScope": "selected_business",
        },
        "definition": {
            "checksum": _definition_checksum(content_type),
            "semanticVersion": None,
            "versioningStatus": "missing",
            "fieldCount": len(fields),
            "requiredFieldCount": sum(
                bool(field.get("required"))
                for field in fields
                if isinstance(field, dict)
            ),
        },
        "permissions": {
            "read": "publishing.pages.read",
            "manage": "publishing.pages.manage",
            "enforcedBy": "business-core",
        },
        "status": "aligned" if not attention else "partial",
        "alignedSurfaces": aligned_count,
        "totalSurfaces": len(surfaces),
        "surfaces": surfaces,
        "attention": attention,
        "missingInputs": ecosystem_alignment.get("missingInputs") or [],
        "invariants": [
            "The selected business is resolved by the authenticated server session.",
            "The client cannot select a runtime database through this projection.",
            "Configuration and source tests do not certify frontend runtime behavior.",
            "A second business must prove absence of the selected business records.",
        ],
    }
