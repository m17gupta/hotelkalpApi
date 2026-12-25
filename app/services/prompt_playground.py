from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


CONTRACT_VERSION = "prompt-playground/v1"
CATALOG_VERSION = "1.0.0"
REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
WORKSPACE_ROOT = REPOSITORY_ROOT.parent

SOURCES = {
    "business-core": {
        "repository": "kalp-business-api",
        "path": REPOSITORY_ROOT / "docs/architecture/governance/PROMPT_PLAYBOOK.md",
        "uri": "repo://kalp-business-api/docs/architecture/governance/PROMPT_PLAYBOOK.md",
        "constitution": "repo://kalp-business-api/docs/00_PROJECT_CONSTITUTION.md",
        "owner": "Business Core architecture owner",
    },
    "mobile": {
        "repository": "kalptree-mobile",
        "path": WORKSPACE_ROOT / "kalptree-mobile/docs/architecture/governance/PROMPT_PLAYBOOK.md",
        "uri": "repo://kalptree-mobile/docs/architecture/governance/PROMPT_PLAYBOOK.md",
        "constitution": "repo://kalptree-mobile/docs/architecture/KALP_MOBILE_CONSTITUTION.md",
        "owner": "Mobile architecture owner",
    },
}

ROLES = ["developer", "designer", "reviewer", "qa", "security_privacy", "operations"]

CATEGORIES: list[dict[str, Any]] = [
    {"id": "business-onboarding", "label": "Business onboarding and activation", "users": ["developer", "reviewer", "qa", "operations"], "requiredFields": ["task", "businessScope", "environment", "observedStage"], "reading": ["constitution", "current_status", "provisioning workflow", "capability lifecycle", "audit/outbox/reconciliation"], "questions": ["Which tenant, business, agency, property and environment identities are verified?", "At which requested/assigned/entitled/activated/configured/healthy/used stage does evidence stop?"], "workflow": ["reproduce", "trace lifecycle stages", "verify identity and authority", "inspect audit/outbox/reconciliation", "test fail-closed paths"], "prohibited": ["inferring activation from assignment", "treating provisioning request as success", "bypassing environment identity"], "escalation": "ADR/RFC when authority, lifecycle ownership or durable workflow states change"},
    {"id": "feature-capability", "label": "Feature, module or capability", "users": ["developer", "designer", "reviewer", "qa"], "requiredFields": ["task", "vertical", "module", "actor", "authorityOwner"], "reading": ["constitution", "current_status", "taxonomy", "architecture", "contracts", "tests"], "questions": ["What owns the outcome and permission?", "What compatibility and rollout boundary applies?"], "workflow": ["map purpose and authority", "define dependency direction", "design contracts and gates", "cover state/offline/telemetry", "test and stage rollout"], "prohibited": ["client-created authority", "ungated navigation", "parallel source of truth"], "escalation": "RFC for a new capability or public contract; ADR for an architecture boundary"},
    {"id": "bug-debug-fix", "label": "Bug, debug and fix", "users": ["developer", "reviewer", "qa", "operations"], "requiredFields": ["task", "expected", "actual", "scope", "reproduction"], "reading": ["debugging guideline", "constitution", "current_status", "history", "code", "contracts", "tests"], "questions": ["What exact evidence and correlation identifier reproduce the issue?", "Is the baseline known-good revision or environment known?"], "workflow": ["reproduce", "compare expected versus actual", "trace end to end", "isolate root cause", "add targeted test", "make minimal safe fix", "run regression and broader gate"], "prohibited": ["debug-only production bypass", "fixing a symptom without root cause", "skipping touched-boundary rules"], "escalation": "ADR/RFC if the minimal fix changes authority, architecture or a public contract"},
    {"id": "ui-ux-design", "label": "UI, UX and design", "users": ["designer", "developer", "reviewer", "qa"], "requiredFields": ["task", "actor", "vertical", "interface", "journey", "viewport"], "reading": ["Mobile Interface and Vertical Reference", "constitution", "current_status", "design system", "API feasibility"], "questions": ["Which verified current screen and evidence class is the baseline?", "Which denied/loading/empty/error/offline/degraded states must be designed?"], "workflow": ["map journey and gate", "reuse tokens and primitives", "validate API/state feasibility", "prototype responsive and accessible states", "design QA and handoff"], "prohibited": ["inventing connected parity", "mock data presented as live", "visual-only authorization"], "escalation": "RFC for a new vertical/interface contract; ADR for design-system or navigation architecture"},
    {"id": "api-contract", "label": "API, consumer or integration contract", "users": ["developer", "reviewer", "qa", "security_privacy"], "requiredFields": ["task", "routeOrEvent", "consumers", "compatibility"], "reading": ["constitution", "OpenAPI", "route/schema/service", "permissions", "consumer adapters", "tests"], "questions": ["Which consumers and versions must remain compatible?", "What are the failure, idempotency and authorization semantics?"], "workflow": ["compare current contract", "classify compatibility", "design migration window", "coordinate consumers", "test old/new/invalid/denied shapes"], "prohibited": ["silent breaking change", "schema-only authorization", "unversioned semantic reinterpretation"], "escalation": "RFC for public or cross-repository contract change"},
    {"id": "security-privacy", "label": "Security, privacy, auth and tenant isolation", "users": ["security_privacy", "developer", "reviewer", "qa"], "requiredFields": ["task", "principal", "scope", "dataClass", "threatBoundary"], "reading": ["constitution", "auth/session model", "permissions", "privacy policy", "threat evidence", "tests"], "questions": ["Which principal and tenant/property scope is authoritative?", "What data, retention, consent and redaction rules apply?"], "workflow": ["map trust boundary", "verify fail-closed authority", "minimize data", "test negative and foreign-scope cases", "obtain approvals"], "prohibited": ["browser-held service secrets", "role-label authority", "PII in prompts/logs/telemetry"], "escalation": "Security/privacy approval; ADR/RFC for trust-boundary or data-flow change"},
    {"id": "data-migration", "label": "Data, storage and migration", "users": ["developer", "reviewer", "qa", "operations"], "requiredFields": ["task", "store", "scope", "migrationDirection", "rollback"], "reading": ["constitution", "data ownership", "schema registry", "migration runner", "backup/recovery", "tests"], "questions": ["What owns the data and how is tenant scope enforced?", "How are rerun, partial failure and rollback handled?"], "workflow": ["inventory schema and consumers", "design forward/backward compatibility", "prove rerun and recovery", "stage rollout", "reconcile evidence"], "prohibited": ["destructive migration without recovery", "cross-tenant default", "unbounded dual write"], "escalation": "ADR for store/ownership change; RFC for cross-service migration"},
    {"id": "quality-release", "label": "Testing, quality, release and Play Store", "users": ["qa", "developer", "reviewer", "operations"], "requiredFields": ["task", "platform", "artifact", "risk", "releaseStage"], "reading": ["constitution", "test matrix", "release guide", "Play checklist", "current status", "rollback evidence"], "questions": ["What artifact/config/revision identity is under test?", "Which gate, device, track and rollback threshold applies?"], "workflow": ["map risk to deterministic gate", "include deliberate failure", "verify artifact provenance", "test staged rollout", "record live gaps"], "prohibited": ["build equals deployed", "Play-ready claim without Console evidence", "release mutation without approval"], "escalation": "Release owner approval; RFC for pipeline or compatibility change"},
    {"id": "telemetry-operations", "label": "Telemetry, analytics, monitoring and operations", "users": ["operations", "developer", "reviewer", "qa", "security_privacy"], "requiredFields": ["task", "signal", "purpose", "owner", "environment"], "reading": ["constitution", "telemetry registry", "privacy/consent", "operations evidence", "retention", "tests"], "questions": ["What decision does the signal support and who owns it?", "Which fields, consent, retention and provider-failure behavior apply?"], "workflow": ["define provider-neutral schema", "classify data", "verify call site", "test redaction/dedup/retry", "separate source from live delivery"], "prohibited": ["telemetry as authority", "unapproved identifiers", "fabricated health"], "escalation": "Privacy approval; RFC for durable event contract"},
    {"id": "docs-governance", "label": "Documentation, status and governance", "users": ROLES, "requiredFields": ["task", "canonicalSource", "evidenceLevel"], "reading": ["constitution", "current_status", "governance index", "debt/exceptions", "ADR/RFC", "task report"], "questions": ["Which source is canonical and what evidence changed?", "Is this a stable rule, volatile status, historical evidence or target?"], "workflow": ["reconcile sources", "label fact versus target", "update one canonical location", "validate links", "record freshness"], "prohibited": ["duplicated volatile truth", "prompt weakening a MUST", "source evidence described as live"], "escalation": "Constitution amendment, ADR or RFC according to governance rules"},
]


def _parse_playbook(text: str) -> dict[str, Any]:
    version = re.search(r"^- Version: \*\*(.+?)\*\*", text, re.MULTILINE)
    verified = re.search(r"^- Last verified: \*\*(.+?)\*\*", text, re.MULTILINE)
    prefix = re.search(r"## Universal prefix\s*```text\s*(.*?)```", text, re.DOTALL)
    prompts = []
    for match in re.finditer(r"^## (\d+)\. (.+?)\s*```text\s*(.*?)```", text, re.MULTILINE | re.DOTALL):
        prompts.append({"id": f"prompt-{match.group(1)}", "title": match.group(2).strip(), "body": match.group(3).strip()})
    if not version or not verified or not prefix or len(prompts) != 10:
        raise ValueError("Canonical playbook schema mismatch.")
    return {"version": version.group(1), "lastVerified": verified.group(1), "universalPrefix": prefix.group(1).strip(), "prompts": prompts}


def build_prompt_playground() -> dict[str, Any]:
    observed_at = datetime.now(UTC).isoformat()
    packs = []
    for key, config in SOURCES.items():
        path = config["path"].resolve()
        allowed_parent = path.parent
        entry = {"id": key, "repository": config["repository"], "owner": config["owner"], "source": config["uri"], "constitution": config["constitution"], "observedAt": observed_at}
        try:
            if not path.is_relative_to(allowed_parent):
                raise OSError("allowlist containment failed")
            parsed = _parse_playbook(path.read_text(encoding="utf-8"))
            entry.update(status="available", freshness="current", **parsed)
        except (OSError, ValueError) as exc:
            entry.update(status="unavailable", freshness="unknown", error=str(exc), version="unknown", lastVerified="unknown", universalPrefix="", prompts=[])
        packs.append(entry)
    return {
        "contractVersion": CONTRACT_VERSION,
        "catalogVersion": CATALOG_VERSION,
        "generatedAt": observed_at,
        "readOnly": True,
        "adaptiveClassification": "disabled",
        "audienceBoundary": "Internal Kalp OS roles only; customer tenants and vertical end-users are disabled by default.",
        "roles": ROLES,
        "categories": CATEGORIES,
        "packs": packs,
        "completionReport": {
            "gitSummary": "1-2 lines",
            "required": ["files/change groups", "tests", "commit message/hash if committed", "pull/merge method", "push result", "local-vs-origin state", "unresolved risks"],
            "unknownRule": "Unavailable repository or CI evidence must be reported as unknown, never inferred.",
        },
        "extensionContract": ["stableId", "audience", "requiredVariables", "authoritySources", "version", "locale", "privacySafetyClass", "owner", "lifecycle", "compatibility", "qualityEvidence", "entitlement", "activation", "authorization"],
    }
