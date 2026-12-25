from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.services import operations
from app.services.capabilities import CAPABILITY_CATALOG
from app.services.telemetry import DEVELOPMENT_ONLY_EVENTS, EVENT_REGISTRY, PROPERTY_SCHEMAS


CONTRACT_VERSION = "engineering-governance/v1"
REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
GOVERNANCE_SOURCES = {
    "constitution": "docs/00_PROJECT_CONSTITUTION.md",
    "current_status": "docs/architecture/CURRENT_STATUS.md",
    "taxonomy": "docs/architecture/TAXONOMY_AND_OBSERVABILITY_CATALOG.md",
    "enforcement": "docs/architecture/governance/ENFORCEMENT_PLAN.md",
    "debt": "docs/architecture/governance/LEGACY_DEBT.md",
    "exceptions": "docs/architecture/governance/EXCEPTIONS.md",
}


def _source(name: str, uri: str, observed_at: str, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "uri": uri,
        "revision": extra.pop("revision", None),
        "evidenceClass": extra.pop("evidence_class", "source"),
        "observedAt": observed_at,
        "verifiedAt": extra.pop("verified_at", None),
        "freshness": extra.pop("freshness", "unknown"),
        "owner": extra.pop("owner", "Business Core architecture owner"),
        "verificationLevel": extra.pop("verification_level", "source"),
        **extra,
    }


def _read_allowlisted(key: str) -> tuple[str | None, str | None]:
    relative = GOVERNANCE_SOURCES[key]
    path = (REPOSITORY_ROOT / relative).resolve()
    if path.parent != (REPOSITORY_ROOT / relative).resolve().parent or not path.is_relative_to(REPOSITORY_ROOT):
        return None, "Source path failed allowlist containment."
    try:
        return path.read_text(encoding="utf-8"), None
    except OSError as exc:
        return None, f"Allowlisted source unavailable: {exc.__class__.__name__}"


def _match(text: str, pattern: str) -> str | None:
    found = re.search(pattern, text, re.MULTILINE)
    return found.group(1).strip() if found else None


def _markdown_rows(text: str, prefix: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in text.splitlines():
        if not line.startswith(f"| {prefix}"):
            continue
        rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def _guarded_source(
    key: str,
    observed_at: str,
    parser: Callable[[str], Any],
    *,
    owner: str = "Business Core architecture owner",
) -> tuple[Any, dict[str, Any]]:
    text, error = _read_allowlisted(key)
    source = _source(
        key.replace("_", " ").title(),
        f"repo://kalp-business-api/{GOVERNANCE_SOURCES[key]}",
        observed_at,
        owner=owner,
        freshness="unavailable" if error else "current",
        status="unavailable" if error else "available",
        error=error,
    )
    if error or text is None:
        return None, source
    try:
        return parser(text), source
    except (KeyError, TypeError, ValueError) as exc:
        source.update(status="partial", freshness="unknown", error=f"Parsed schema mismatch: {exc}")
        return None, source


def build_engineering_governance(db: Session) -> dict[str, Any]:
    observed_at = datetime.now(UTC).isoformat()
    sources: list[dict[str, Any]] = []

    constitution, source = _guarded_source(
        "constitution",
        observed_at,
        lambda text: {
            "version": _match(text, r"^- Version: \*\*(.+?)\*\*$") or "unknown",
            "status": _match(text, r"^- Status: \*\*(.+?)\*\*" ) or "unknown",
            "adopted": _match(text, r"^- Adopted: \*\*(.+?)\*\*") or "unknown",
            "classes": [
                {"id": "S0", "label": "Stop-ship", "state": "enforced"},
                {"id": "S1", "label": "Changed surface", "state": "enforced"},
                {"id": "S2", "label": "Registered migration target", "state": "registered"},
            ],
        },
    )
    sources.append(source)

    current, source = _guarded_source(
        "current_status",
        observed_at,
        lambda text: {
            "lastVerified": _match(text, r"^- Last source verification: \*\*(.+?)\*\*") or "unknown",
            "verificationLevel": _match(text, r"^- Verified state: (.+)$") or "unknown",
            "rows": [
                {"area": cells[0], "status": cells[1], "evidence": cells[2], "verification": cells[3], "lastVerified": cells[4]}
                for cells in _markdown_rows(text, "Route surface/versioning") + _markdown_rows(text, "Test/CI gate") + _markdown_rows(text, "Deployment/live state")
                if len(cells) >= 5
            ],
        },
    )
    sources.append(source)

    enforcement, source = _guarded_source(
        "enforcement",
        observed_at,
        lambda text: {
            "currentStage": "E0",
            "currentClaim": "Existing CI compile and critical-profile evidence only; governance and drift gates are not yet automated.",
            "targetStages": re.findall(r"^### (Stage E\d[^—\n]*)(?: — |$)(.+)$", text, re.MULTILINE),
        },
        owner="QA owner",
    )
    sources.append(source)

    debt, source = _guarded_source(
        "debt",
        observed_at,
        lambda text: [
            {
                "id": cells[0], "status": cells[1], "clauses": cells[2], "summary": cells[3],
                "containment": cells[4], "owner": cells[5], "dependency": cells[6],
                "acceptanceEvidence": cells[7], "milestone": cells[8],
            }
            for cells in (_markdown_rows(text, f"KB-CD-{index:03d}") for index in range(1, 100))
            for cells in cells
            if len(cells) >= 9
        ],
    )
    sources.append(source)

    exceptions, source = _guarded_source(
        "exceptions", observed_at,
        lambda text: {"active": [] if "There are no active exceptions" in text else None, "status": "none" if "There are no active exceptions" in text else "unknown"},
    )
    sources.append(source)

    _, source = _guarded_source("taxonomy", observed_at, lambda text: {"version": _match(text, r"^- Version: \*\*(.+?)\*\*") or "unknown"})
    sources.append(source)

    capability_source = _source(
        "Capability catalogue", "python://app.services.capabilities.CAPABILITY_CATALOG", observed_at,
        owner="Platform policy owner", freshness="observed_now", status="available",
    )
    sources.append(capability_source)
    capabilities = [
        {
            "vertical": "commerce" if item["code"].startswith("commerce.") else "platform",
            "module": item.get("group", "unknown"), "capability": item["code"], "label": item["label"],
            "permissionActions": [], "mobileProjection": "unknown",
            "states": {"defined": True, "assigned": "unknown", "entitled": "unknown", "activated": "unknown", "configured": "unknown", "healthy": "unknown", "used": "unknown"},
            "source": capability_source["uri"],
        }
        for item in CAPABILITY_CATALOG
    ]

    telemetry_source = _source(
        "Provider-neutral telemetry registry", "python://app.services.telemetry.EVENT_REGISTRY", observed_at,
        owner="Telemetry and privacy owners", freshness="observed_now", status="partial",
        verification_level="source", note="Registry presence does not prove an implemented call site or provider delivery.",
    )
    sources.append(telemetry_source)
    analytics = [
        {
            "event": event, "registered": True,
            "implementedCallSite": True if event in {"business_provisioning_completed", "business_provisioning_failed"} else "unknown",
            "privacyConsent": "schema_bounded_policy_pending", "adapter": "provider-neutral; PostHog optional",
            "environment": "development_only" if event in DEVELOPMENT_ONLY_EVENTS else "production_eligible_unverified",
            "schema": PROPERTY_SCHEMAS[event].__name__, "source": telemetry_source["uri"],
        }
        for event in sorted(EVENT_REGISTRY)
    ]

    operations_source = _source(
        "Operations overview", "api://GET /v2/operations/overview", observed_at,
        owner="Operations evidence owner", evidence_class="local_runtime", freshness="unknown", status="unavailable",
        verification_level="local runtime",
    )
    try:
        operations_data = operations.overview(db)
        operations_source.update(status="available", freshness="as_reported_by_operations", verifiedAt=observed_at)
    except Exception as exc:  # projection boundary: one failed source must not fail the workspace
        operations_data = None
        operations_source["error"] = f"Operations projection unavailable: {exc.__class__.__name__}"
    sources.append(operations_source)

    unavailable = sum(1 for item in sources if item.get("status") == "unavailable")
    partial = sum(1 for item in sources if item.get("status") == "partial")
    gaps = [
        {"priority": "P0", "owner": "API architecture + QA", "gap": "Deterministic route/import/OpenAPI/alias drift gates are not connected.", "dependency": "Enforcement E1", "acceptanceCriteria": "Deliberate-failure fixtures block CI and publish a versioned diff artifact.", "evidence": "repo://kalp-business-api/docs/architecture/governance/ENFORCEMENT_PLAN.md"},
        {"priority": "P1", "owner": "Identity/access + platform policy", "gap": "Capability permission, entitlement, activation, configuration, health and use remain fragmented.", "dependency": "Constitution section 9.1 projection", "acceptanceCriteria": "One versioned read projection exposes each independent state with revocation and negative tests.", "evidence": "repo://kalp-business-api/docs/architecture/governance/LEGACY_DEBT.md#KB-CD-002"},
        {"priority": "P1", "owner": "Telemetry + privacy", "gap": "Most registered analytics events have no verified call-site, consent, retention or deployed-delivery evidence.", "dependency": "Privacy approval and call-site inventory", "acceptanceCriteria": "Every event row has trigger, schema, privacy/consent, retention, call-site and adapter test evidence.", "evidence": telemetry_source["uri"]},
    ]
    return {
        "contractVersion": CONTRACT_VERSION, "generatedAt": observed_at, "readOnly": True,
        "authorityBoundary": "Read-only projection only. Business Core, Operations, source control/CI and owning governance records remain authoritative.",
        "summary": {"sources": len(sources), "available": len(sources) - unavailable - partial, "partial": partial, "unavailable": unavailable, "actionableGaps": len(gaps)},
        "sources": sources,
        "sections": {
            "compliance": {"constitution": constitution, "currentStatus": current},
            "architectureContracts": {"routeDrift": "unknown", "importDrift": "unknown", "openApiDrift": "unknown", "aliasDrift": "unknown", "reason": "No live source-control or CI evidence provider is connected."},
            "capabilities": capabilities,
            "delivery": enforcement,
            "operations": {"overview": operations_data, "audit": {"uri": "api://GET /platform/audit", "status": "available_not_queried"}, "outbox": {"uri": "api://GET /platform/outbox", "status": "available_not_queried"}},
            "debtDecisions": {"debt": debt or [], "exceptions": exceptions, "adrs": {"status": "indexed_not_parsed"}, "rfcs": {"status": "indexed_not_parsed"}},
            "analyticsCoverage": analytics,
        },
        "gaps": gaps,
    }
