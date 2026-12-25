from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.authz import PERMISSION_REGISTRY
from app.db.models import (
    AdaptationArtifactModel,
    AdaptationProjectModel,
    TenantModel,
    VerticalDefinitionIdentityModel,
    VerticalDefinitionModel,
    VerticalDefinitionRevisionModel,
)
from app.repositories.platform import create_audit_event
from app.schemas.vertical_definition import (
    ELEMENT_KINDS,
    LifecycleStatus,
    VerticalDefinitionDraft,
)
from app.services.admin_experience import PROJECT_ARCHETYPES
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.ecosystem_contract import (
    ai_adaptability_policy,
    algorithmic_decision_policy,
    autofill_policy,
    decision_routing_policy,
)


CONTRACT_VERSION = "1.0.0"
EVIDENCE_FRESHNESS = timedelta(days=7)
CHECKSUM_RE = re.compile(r"^sha256:[a-f0-9]{64}$")
LIFECYCLE_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"designed"},
    "designed": {"draft", "calibrating"},
    "calibrating": {"designed", "pilot"},
    "pilot": {"calibrating", "approved"},
    "approved": {"deprecated"},
    "deprecated": set(),
}

ELEMENT_TAXONOMY: tuple[dict[str, Any], ...] = (
    {"kind": "capability", "purpose": "A complete business outcome with data, permissions and lifecycle.", "becomesThisWhen": "It can be accepted as an end-to-end business ability.", "mayContain": ["module", "feature", "workflow", "data_domain"], "defaultLimit": 80},
    {"kind": "module", "purpose": "A navigable workspace grouping related capabilities.", "becomesThisWhen": "It needs its own Admin boundary and owns more than one operation.", "mayContain": ["capability", "feature", "route"], "defaultLimit": 50},
    {"kind": "feature", "purpose": "Optional behavior inside an existing capability.", "becomesThisWhen": "Removing it does not remove the parent business outcome.", "mayContain": [], "defaultLimit": 200},
    {"kind": "plugin", "purpose": "A separately versioned extension loaded through a declared interface.", "becomesThisWhen": "It can be installed or removed without changing core authority.", "mayContain": ["connector", "feature"], "defaultLimit": 40},
    {"kind": "connector", "purpose": "A governed boundary to an external provider or channel.", "becomesThisWhen": "Credentials, retries, webhooks or external rate limits are involved.", "mayContain": [], "defaultLimit": 80},
    {"kind": "data_domain", "purpose": "An owned business record family and its storage authority.", "becomesThisWhen": "Records share ownership, retention and tenant-isolation rules.", "mayContain": ["content_type"], "defaultLimit": 100},
    {"kind": "content_type", "purpose": "Structured editorial data with validation and publishing lifecycle.", "becomesThisWhen": "Business users define repeatable content records rather than operational transactions.", "mayContain": [], "defaultLimit": 200},
    {"kind": "workflow", "purpose": "States, transitions, approvals, events and compensation.", "becomesThisWhen": "The element changes over time through governed transitions.", "mayContain": [], "defaultLimit": 100},
    {"kind": "permission", "purpose": "A server-enforced action boundary from the canonical permission registry.", "becomesThisWhen": "Different roles may be allowed or denied the operation.", "mayContain": [], "defaultLimit": 250},
    {"kind": "route", "purpose": "A code-owned Admin or public navigation destination.", "becomesThisWhen": "Users need a stable address to reach a surface.", "mayContain": [], "defaultLimit": 200},
    {"kind": "section", "purpose": "A reusable presentation block with explicit data bindings.", "becomesThisWhen": "The layout block can be placed in pages without owning a business lifecycle.", "mayContain": [], "defaultLimit": 300},
    {"kind": "template", "purpose": "An immutable versioned arrangement of pages, sections or documents.", "becomesThisWhen": "A reusable starting arrangement needs lineage and upgrade compatibility.", "mayContain": ["section", "theme"], "defaultLimit": 100},
    {"kind": "theme", "purpose": "Presentation tokens only: typography, color, spacing and visual rules.", "becomesThisWhen": "It changes appearance without changing content, permissions or behavior.", "mayContain": [], "defaultLimit": 30},
    {"kind": "agent", "purpose": "A bounded reasoning role with declared tools, permissions and approvals.", "becomesThisWhen": "AI performs a repeatable responsibility rather than a single prompt.", "mayContain": ["workflow", "permission"], "defaultLimit": 50},
    {"kind": "adapt_profile", "purpose": "Deterministic compatibility rules and evidence requirements for Adapt.", "becomesThisWhen": "A vertical must remain compatible across source, Admin, data and runtime changes.", "mayContain": [], "defaultLimit": 10},
)


def _normalize_canonical(value: Any, *, key: str | None = None) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Canonical JSON rejects non-finite numbers")
        if value == 0:
            return 0
        return int(value) if value.is_integer() else value
    if isinstance(value, str):
        normalized = unicodedata.normalize("NFC", value.replace("\r\n", "\n").replace("\r", "\n"))
        if (key or "").lower().endswith("path") or key in {"repositoryPaths", "affectedPaths"}:
            normalized = re.sub(r"/+", "/", normalized.replace("\\", "/"))
            if normalized.startswith("./"):
                normalized = normalized[2:]
        return normalized
    if isinstance(value, list):
        return [_normalize_canonical(item, key=key) for item in value]
    if isinstance(value, dict):
        return {
            item_key: _normalize_canonical(value[item_key], key=item_key)
            for item_key in sorted(value)
        }
    raise TypeError(f"Canonical JSON rejects {type(value).__name__}")


def _canonical(value: Any) -> str:
    return json.dumps(
        _normalize_canonical(value),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def definition_checksum(definition: dict[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(_canonical(definition).encode("utf-8")).hexdigest()


def _cycle_nodes(definition: VerticalDefinitionDraft) -> list[str]:
    graph = {
        f"{item.kind}:{item.key}": list(item.dependsOn)
        for item in definition.elements
    }
    visited: set[str] = set()
    active: set[str] = set()
    cycles: set[str] = set()

    def visit(node: str) -> None:
        if node in active:
            cycles.add(node)
            return
        if node in visited:
            return
        active.add(node)
        for dependency in graph.get(node, []):
            visit(dependency)
        active.remove(node)
        visited.add(node)

    for node in graph:
        visit(node)
    return sorted(cycles)


def evaluate_vertical_readiness(definition: VerticalDefinitionDraft) -> dict[str, Any]:
    by_kind: dict[str, list[str]] = defaultdict(list)
    for item in definition.elements:
        by_kind[item.kind].append(item.key)

    checks: list[dict[str, Any]] = []

    def check(key: str, passed: bool, detail: str, required_for: list[str]) -> None:
        checks.append({
            "key": key,
            "status": "pass" if passed else "fail",
            "detail": detail,
            "requiredFor": required_for,
        })

    check("capability", bool(by_kind["capability"]), "At least one complete business capability is declared.", ["designed"])
    check("module", bool(by_kind["module"]), "At least one navigable module groups the vertical capabilities.", ["designed"])
    check("data_domain", bool(by_kind["data_domain"]), "At least one tenant-scoped data domain is declared.", ["designed"])
    check("permission", bool(by_kind["permission"]), "Server-enforced permissions are declared.", ["designed"])

    unknown_permissions = sorted(set(by_kind["permission"]) - set(PERMISSION_REGISTRY))
    check(
        "permission_registry",
        not unknown_permissions,
        "Every permission exists in the Business Core registry."
        if not unknown_permissions
        else "Unknown permissions: " + ", ".join(unknown_permissions),
        ["designed"],
    )
    check(
        "admin_archetype",
        definition.adminArchetype in PROJECT_ARCHETYPES,
        "A supported Admin archetype is selected.",
        ["designed"],
    )
    cycles = _cycle_nodes(definition)
    check(
        "dependency_graph",
        not cycles,
        "Element dependencies are acyclic."
        if not cycles
        else "Dependency cycles include: " + ", ".join(cycles),
        ["designed"],
    )
    check(
        "adapt_profile",
        bool(definition.adapt.profileKey and by_kind["adapt_profile"]),
        "A versioned Adapt profile is declared as an ecosystem element.",
        ["designed"],
    )
    check(
        "adapt_evidence_policy",
        bool(definition.adapt.evidenceRequirements),
        "Adapt evidence requirements are explicit.",
        ["designed"],
    )
    check(
        "pilot_business",
        bool(definition.adapt.pilotTenantSlug),
        "A pilot business is selected for calibration.",
        ["calibrating"],
    )
    check(
        "runtime_evidence",
        False,
        "A current, scope-bound Adapt Artifact must be supplied during lifecycle transition.",
        ["pilot", "approved"],
    )
    check(
        "rollback",
        bool(definition.adapt.rollbackPlanRef),
        "A rollback or compatibility fallback is declared.",
        ["approved"],
    )
    check(
        "onboarding_infrastructure",
        not definition.onboardingEligible or bool(definition.infrastructureRequirements),
        "Onboarding infrastructure requirements are explicit when onboarding is enabled.",
        ["approved"],
    )

    # Later stages retain the prerequisites of earlier stages. Registry drift
    # (for example a removed permission) must not disappear at approval time.
    stages = ("designed", "calibrating", "pilot", "approved")
    blockers_by_status = {
        status: [
            item for item in checks
            if item["status"] == "fail"
            and set(item["requiredFor"]).intersection(stages[: index + 1])
        ]
        for index, status in enumerate(stages)
    }
    return {
        "contractVersion": CONTRACT_VERSION,
        "status": "ready" if not blockers_by_status["approved"] else "partial",
        "checks": checks,
        "blockersByLifecycle": blockers_by_status,
        "elementCounts": {kind: len(by_kind[kind]) for kind in ELEMENT_KINDS},
        "invariants": [
            "Business Core owns definition, lifecycle, permissions and activation.",
            "Kalp Adapt plans and assesses compatibility but cannot promote a definition.",
            "Dynamic composition cannot select a tenant database or bypass server permissions.",
            "A draft does not create routes, databases, deployments or public releases.",
        ],
    }


def build_adapt_context(definition: VerticalDefinitionDraft) -> dict[str, Any]:
    """Return Business Core-owned input from which Adapt may derive a plan."""
    readiness = evaluate_vertical_readiness(definition)
    target = {
        "verticalKey": definition.key,
        "definitionChecksum": definition_checksum(definition.model_dump(mode="json")),
        "pilotTenantSlug": definition.adapt.pilotTenantSlug,
        "sourceVerticalKey": definition.adapt.sourceVerticalKey,
    }
    context = {
        "schemaVersion": CONTRACT_VERSION,
        "kind": "VERTICAL_ADAPT_CONTEXT",
        "authority": "BUSINESS_CORE",
        "artifactStatus": "IMMUTABLE_DEFINITION_CONTEXT_NOT_ADAPT_PLAN",
        "target": target,
        "elementInventory": [
            {
                "identity": f"{item.kind}:{item.key}",
                "kind": item.kind,
                "key": item.key,
                "version": item.version,
                "required": item.required,
                "dependsOn": item.dependsOn,
            }
            for item in definition.elements
        ],
        "missingInputs": [
            {"key": item["key"], "detail": item["detail"]}
            for item in readiness["checks"]
            if item["status"] == "fail"
        ],
        "evidenceRequirements": definition.adapt.evidenceRequirements,
        "constraints": readiness["invariants"],
    }
    context["contextChecksum"] = definition_checksum(context)
    return context


def taxonomy_catalog() -> dict[str, Any]:
    return {
        "contractVersion": CONTRACT_VERSION,
        "elementKinds": list(ELEMENT_TAXONOMY),
        "lifecycle": list(LIFECYCLE_TRANSITIONS),
        "transitions": {key: sorted(value) for key, value in LIFECYCLE_TRANSITIONS.items()},
        "limits": {
            "maxElementsPerVertical": 200,
            "maxDependenciesPerElement": 50,
            "maxAliases": 30,
            "maxEvidenceRequirements": 50,
        },
        "aiAdaptability": ai_adaptability_policy(),
        "autofill": autofill_policy(),
        "decisionRouting": decision_routing_policy(),
        "algorithmicDecisions": algorithmic_decision_policy(),
    }


def _latest_revision(db: Session, vertical: VerticalDefinitionModel) -> VerticalDefinitionRevisionModel:
    revision = db.scalar(
        select(VerticalDefinitionRevisionModel).where(
            VerticalDefinitionRevisionModel.vertical_id == vertical.id,
            VerticalDefinitionRevisionModel.version == vertical.current_version,
        )
    )
    if revision is None:
        raise NotFoundError(f"Current revision for vertical '{vertical.vertical_key}' was not found.")
    return revision


def _revision_by_version(
    db: Session,
    vertical: VerticalDefinitionModel,
    version: int,
) -> VerticalDefinitionRevisionModel:
    revision = db.scalar(
        select(VerticalDefinitionRevisionModel).where(
            VerticalDefinitionRevisionModel.vertical_id == vertical.id,
            VerticalDefinitionRevisionModel.version == version,
        )
    )
    if revision is None:
        raise NotFoundError(
            f"Revision {version} for vertical '{vertical.vertical_key}' was not found."
        )
    return revision


def approved_vertical_projections(db: Session) -> dict[str, dict[str, Any]]:
    """Return runtime-safe projections from approved revisions only.

    A newer draft never changes this view. Aliases resolve to the same canonical
    projection, but the canonical key remains explicit in the returned payload.
    """
    projections: dict[str, dict[str, Any]] = {}
    rows = db.scalars(
        select(VerticalDefinitionModel).where(
            VerticalDefinitionModel.approved_version.is_not(None)
        )
    ).all()
    for row in rows:
        if row.approved_version is None:
            continue
        revision = _revision_by_version(db, row, row.approved_version)
        definition = VerticalDefinitionDraft.model_validate(revision.definition_json)
        by_kind: dict[str, list[str]] = defaultdict(list)
        admin_modules: list[str] = []
        feature_flags: list[str] = []
        sample_data_packs: list[str] = []
        template_keys: list[str] = []
        for element in definition.elements:
            by_kind[element.kind].append(element.key)
            if element.kind == "module" and isinstance(element.config.get("adminModuleKey"), str):
                admin_modules.append(element.config["adminModuleKey"])
            if element.kind == "feature" and isinstance(element.config.get("featureFlag"), str):
                feature_flags.append(element.config["featureFlag"])
            if element.kind == "data_domain" and isinstance(element.config.get("samplePack"), str):
                sample_data_packs.append(element.config["samplePack"])
            if element.kind == "template" and isinstance(element.config.get("templateKey"), str):
                template_keys.append(element.config["templateKey"])
        projection = {
            "key": definition.key,
            "aliases": list(definition.aliases),
            "label": definition.label,
            "version": revision.version,
            "checksum": revision.definition_checksum,
            "onboardingEligible": definition.onboardingEligible,
            "infrastructureRequirements": list(definition.infrastructureRequirements),
            "adminArchetype": definition.adminArchetype,
            "modules": sorted(by_kind["module"]),
            "capabilities": sorted(by_kind["capability"]),
            "features": sorted(by_kind["feature"]),
            "permissions": sorted(by_kind["permission"]),
            "dataDomains": sorted(by_kind["data_domain"]),
            "contentTypes": sorted(by_kind["content_type"]),
            "templates": sorted(by_kind["template"]),
            "themes": sorted(by_kind["theme"]),
            "adminModules": sorted(set(admin_modules)),
            "featureFlags": sorted(set(feature_flags)),
            "sampleDataPacks": sorted(set(sample_data_packs)),
            "templateKeys": sorted(set(template_keys)),
            "readiness": revision.readiness_json,
            "source": "approved-vertical-definition",
        }
        for identity in (definition.key, *definition.aliases):
            projections[identity] = projection
    return projections


def get_approved_vertical_projection(
    db: Session,
    *,
    vertical_key_or_alias: str,
) -> dict[str, Any] | None:
    return approved_vertical_projections(db).get(vertical_key_or_alias)


def _parse_observed_at(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("Adapt Evidence is missing an observedAt timestamp.")
    try:
        observed_at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValidationError("Adapt Evidence observedAt must be an ISO-8601 timestamp.") from exc
    if observed_at.tzinfo is None:
        raise ValidationError("Adapt Evidence observedAt must include a timezone.")
    return observed_at.astimezone(timezone.utc)


def _validated_evidence_bindings(
    db: Session,
    *,
    vertical_id: str,
    definition_revision: int,
    definition: VerticalDefinitionDraft,
    expected_definition_checksum: str,
    artifact_ids: list[str],
) -> list[dict[str, Any]]:
    if not artifact_ids:
        return []
    bindings: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    for artifact_id in dict.fromkeys(artifact_ids):
        artifact = db.get(AdaptationArtifactModel, artifact_id)
        if artifact is None:
            raise ValidationError(f"Adapt Artifact '{artifact_id}' was not found.")
        project = db.get(AdaptationProjectModel, artifact.project_id)
        tenant = db.get(TenantModel, project.tenant_id) if project is not None else None
        metadata = artifact.metadata_json or {}
        if artifact.artifact_type != "vertical_runtime_readiness":
            raise ValidationError(
                f"Adapt Artifact '{artifact_id}' is not Vertical runtime-readiness Evidence."
            )
        if artifact.status not in {"candidate", "verified"}:
            raise ValidationError(f"Adapt Artifact '{artifact_id}' is not active Evidence.")
        if metadata.get("revokedAt") or metadata.get("supersededByArtifactId"):
            raise ValidationError(f"Adapt Artifact '{artifact_id}' is revoked or superseded.")
        if not artifact.checksum or not CHECKSUM_RE.fullmatch(artifact.checksum):
            raise ValidationError(f"Adapt Artifact '{artifact_id}' has no canonical checksum.")
        if tenant is None or tenant.slug != definition.adapt.pilotTenantSlug:
            raise ValidationError(f"Adapt Artifact '{artifact_id}' is outside the pilot tenant scope.")
        if metadata.get("definitionChecksum") != expected_definition_checksum:
            raise ValidationError(f"Adapt Artifact '{artifact_id}' targets another Vertical Definition.")
        if metadata.get("verticalDefinitionId") != vertical_id or metadata.get("definitionRevision") != definition_revision:
            raise ValidationError(f"Adapt Artifact '{artifact_id}' targets another Vertical Definition revision.")
        if artifact.source_revision != str(definition_revision):
            raise ValidationError(f"Adapt Artifact '{artifact_id}' has an invalid Artifact revision.")
        plan_checksum = str(metadata.get("planChecksum") or "")
        if not CHECKSUM_RE.fullmatch(plan_checksum):
            raise ValidationError(f"Adapt Artifact '{artifact_id}' has no bound Adapt plan checksum.")
        plan_artifact_id = str(metadata.get("planArtifactId") or "")
        plan_artifact = db.get(AdaptationArtifactModel, plan_artifact_id) if plan_artifact_id else None
        if plan_artifact is None:
            raise ValidationError(f"Adapt Artifact '{artifact_id}' references an unknown Vertical Adaptation Plan Artifact.")
        plan_metadata = plan_artifact.metadata_json or {}
        if plan_artifact.artifact_type != "vertical_adaptation_plan":
            raise ValidationError(f"Adapt Artifact '{artifact_id}' does not reference a Vertical Adaptation Plan Artifact.")
        if plan_artifact.status != "verified" or plan_metadata.get("revokedAt") or plan_metadata.get("supersededByArtifactId"):
            raise ValidationError(f"Vertical Adaptation Plan Artifact '{plan_artifact_id}' is not the active immutable revision.")
        if plan_artifact.project_id != artifact.project_id:
            raise ValidationError(f"Vertical Adaptation Plan Artifact '{plan_artifact_id}' is outside the Evidence project scope.")
        if (
            plan_artifact.checksum != plan_checksum
            or plan_metadata.get("planChecksum") != plan_checksum
            or plan_metadata.get("authority") != "KALP_ADAPT"
            or plan_metadata.get("verticalDefinitionId") != vertical_id
            or plan_metadata.get("definitionRevision") != definition_revision
            or plan_metadata.get("definitionChecksum") != expected_definition_checksum
            or plan_artifact.source_revision != str(definition_revision)
        ):
            raise ValidationError(f"Vertical Adaptation Plan Artifact '{plan_artifact_id}' provenance does not match the Evidence target.")
        if metadata.get("assessmentStatus") != "EVIDENCE_COMPLETE":
            raise ValidationError(f"Adapt Artifact '{artifact_id}' is not evidence-complete.")
        if metadata.get("producerAuthority") != "KALP_ADAPT":
            raise ValidationError(f"Adapt Artifact '{artifact_id}' was not assessed by Kalp Adapt.")
        if metadata.get("observationAuthority") != "KALP_OPERATIONS":
            raise ValidationError(f"Adapt Artifact '{artifact_id}' lacks Operations observation authority.")
        observed_at = _parse_observed_at(metadata.get("observedAt"))
        if observed_at > now + timedelta(minutes=5) or now - observed_at > EVIDENCE_FRESHNESS:
            raise ValidationError(f"Adapt Artifact '{artifact_id}' is stale or future-dated.")
        environment = str(metadata.get("environment") or "").strip()
        if not environment:
            raise ValidationError(f"Adapt Artifact '{artifact_id}' has no environment scope.")
        bindings.append({
            "artifactId": artifact.id,
            "artifactChecksum": artifact.checksum,
            "planArtifactId": plan_artifact.id,
            "projectId": artifact.project_id,
            "tenantSlug": tenant.slug,
            "definitionChecksum": expected_definition_checksum,
            "planChecksum": plan_checksum,
            "definitionRevision": definition_revision,
            "environment": environment,
            "observedAt": observed_at.isoformat(),
        })
    return bindings


def _serialize(vertical: VerticalDefinitionModel, revision: VerticalDefinitionRevisionModel) -> dict[str, Any]:
    return {
        "id": vertical.id,
        "key": vertical.vertical_key,
        "label": vertical.label,
        "lifecycleStatus": vertical.lifecycle_status,
        "currentVersion": vertical.current_version,
        "currentChecksum": vertical.current_checksum,
        "approvedVersion": vertical.approved_version,
        "approvedChecksum": vertical.approved_checksum,
        "builtIn": vertical.built_in,
        "definition": revision.definition_json,
        "adaptContext": revision.adapt_context_json,
        "readiness": revision.readiness_json,
        "evidenceBindings": revision.evidence_bindings_json or [],
        "changeSummary": revision.change_summary,
        "createdBy": vertical.created_by,
        "updatedBy": vertical.updated_by,
        "createdAt": vertical.created_at.isoformat(),
        "updatedAt": vertical.updated_at.isoformat(),
    }


def list_vertical_definitions(db: Session) -> list[dict[str, Any]]:
    rows = db.scalars(select(VerticalDefinitionModel).order_by(VerticalDefinitionModel.vertical_key)).all()
    return [_serialize(row, _latest_revision(db, row)) for row in rows]


def get_vertical_definition(db: Session, *, vertical_key: str) -> dict[str, Any]:
    row = db.scalar(select(VerticalDefinitionModel).where(VerticalDefinitionModel.vertical_key == vertical_key))
    if row is None:
        raise NotFoundError(f"Vertical definition '{vertical_key}' was not found.")
    return _serialize(row, _latest_revision(db, row))


def _assert_aliases_available(db: Session, definition: VerticalDefinitionDraft, *, current_id: str | None = None) -> None:
    requested = {definition.key, *definition.aliases}
    identities = db.scalars(
        select(VerticalDefinitionIdentityModel).where(
            VerticalDefinitionIdentityModel.identity.in_(requested)
        )
    ).all()
    overlap = sorted(
        item.identity
        for item in identities
        if current_id is None or item.vertical_id != current_id
    )
    if overlap:
        raise ConflictError("Vertical key or alias is already registered: " + ", ".join(overlap))


def _register_identities(
    db: Session,
    *,
    vertical: VerticalDefinitionModel,
    definition: VerticalDefinitionDraft,
    version: int,
) -> None:
    existing = {
        item.identity
        for item in db.scalars(
            select(VerticalDefinitionIdentityModel).where(
                VerticalDefinitionIdentityModel.vertical_id == vertical.id
            )
        )
    }
    requested = {definition.key, *definition.aliases}
    for identity in sorted(requested - existing):
        db.add(VerticalDefinitionIdentityModel(
            vertical_id=vertical.id,
            identity=identity,
            identity_type="canonical" if identity == definition.key else "alias",
            introduced_version=version,
        ))
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(
            "A vertical key or alias was claimed concurrently; refresh and retry."
        ) from exc


def _create_revision(
    db: Session,
    *,
    vertical: VerticalDefinitionModel,
    definition: VerticalDefinitionDraft,
    version: int,
    lifecycle_status: LifecycleStatus,
    actor_user_id: str,
    change_summary: str,
    evidence_bindings: list[dict[str, Any]] | None = None,
) -> VerticalDefinitionRevisionModel:
    definition_json = definition.model_dump(mode="json")
    checksum = definition_checksum(definition_json)
    readiness = evaluate_vertical_readiness(definition)
    adapt_context = build_adapt_context(definition)
    revision = VerticalDefinitionRevisionModel(
        vertical_id=vertical.id,
        version=version,
        schema_version=definition.schemaVersion,
        lifecycle_status=lifecycle_status,
        definition_checksum=checksum,
        definition_json=definition_json,
        adapt_context_json=adapt_context,
        readiness_json=readiness,
        evidence_bindings_json=evidence_bindings or [],
        change_summary=change_summary,
        created_by=actor_user_id,
    )
    db.add(revision)
    vertical.label = definition.label
    vertical.lifecycle_status = lifecycle_status
    vertical.current_version = version
    vertical.current_checksum = checksum
    vertical.updated_by = actor_user_id
    if lifecycle_status == "approved":
        vertical.approved_version = version
        vertical.approved_checksum = checksum
    db.add(vertical)
    db.flush()
    return revision


def create_vertical_definition(
    db: Session,
    *,
    definition: VerticalDefinitionDraft,
    actor_user_id: str,
    change_summary: str,
) -> dict[str, Any]:
    _assert_aliases_available(db, definition)
    row = VerticalDefinitionModel(
        vertical_key=definition.key,
        label=definition.label,
        lifecycle_status="draft",
        current_version=1,
        current_checksum=definition_checksum(definition.model_dump(mode="json")),
        created_by=actor_user_id,
        updated_by=actor_user_id,
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(
            "A vertical key was claimed concurrently; refresh and retry."
        ) from exc
    _register_identities(db, vertical=row, definition=definition, version=1)
    revision = _create_revision(
        db,
        vertical=row,
        definition=definition,
        version=1,
        lifecycle_status="draft",
        actor_user_id=actor_user_id,
        change_summary=change_summary,
    )
    create_audit_event(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        action="platform.vertical_definition.created",
        subject_type="vertical_definition",
        subject_id=row.id,
        metadata_json={"verticalKey": row.vertical_key, "version": 1, "checksum": row.current_checksum},
    )
    db.commit()
    return _serialize(row, revision)


def revise_vertical_definition(
    db: Session,
    *,
    vertical_key: str,
    expected_version: int,
    definition: VerticalDefinitionDraft,
    actor_user_id: str,
    change_summary: str,
) -> dict[str, Any]:
    row = db.scalar(
        select(VerticalDefinitionModel)
        .where(VerticalDefinitionModel.vertical_key == vertical_key)
        .with_for_update()
    )
    if row is None:
        raise NotFoundError(f"Vertical definition '{vertical_key}' was not found.")
    if row.current_version != expected_version:
        raise ConflictError(
            f"Vertical version changed from {expected_version} to {row.current_version}; refresh before revising."
        )
    if definition.key != vertical_key:
        raise ValidationError("A vertical's canonical key cannot change in a revision; add an alias instead.")
    current = _latest_revision(db, row)
    previous_aliases = set(current.definition_json.get("aliases") or [])
    removed_aliases = sorted(previous_aliases - set(definition.aliases))
    if removed_aliases:
        raise ValidationError(
            "Vertical aliases are durable and cannot be removed: "
            + ", ".join(removed_aliases)
        )
    _assert_aliases_available(db, definition, current_id=row.id)
    _register_identities(
        db,
        vertical=row,
        definition=definition,
        version=expected_version + 1,
    )
    revision = _create_revision(
        db,
        vertical=row,
        definition=definition,
        version=expected_version + 1,
        lifecycle_status="draft",
        actor_user_id=actor_user_id,
        change_summary=change_summary,
    )
    create_audit_event(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        action="platform.vertical_definition.revised",
        subject_type="vertical_definition",
        subject_id=row.id,
        metadata_json={"verticalKey": row.vertical_key, "version": revision.version, "checksum": revision.definition_checksum},
    )
    db.commit()
    return _serialize(row, revision)


def transition_vertical_definition(
    db: Session,
    *,
    vertical_key: str,
    expected_version: int,
    target_status: LifecycleStatus,
    adapt_artifact_ids: list[str],
    actor_user_id: str,
    change_summary: str,
) -> dict[str, Any]:
    row = db.scalar(
        select(VerticalDefinitionModel)
        .where(VerticalDefinitionModel.vertical_key == vertical_key)
        .with_for_update()
    )
    if row is None:
        raise NotFoundError(f"Vertical definition '{vertical_key}' was not found.")
    if row.current_version != expected_version:
        raise ConflictError(
            f"Vertical version changed from {expected_version} to {row.current_version}; refresh before promoting."
        )
    if target_status not in LIFECYCLE_TRANSITIONS.get(row.lifecycle_status, set()):
        raise ValidationError(
            f"Vertical lifecycle cannot transition from '{row.lifecycle_status}' to '{target_status}'."
        )
    current = _latest_revision(db, row)
    definition = VerticalDefinitionDraft.model_validate(current.definition_json)
    readiness = evaluate_vertical_readiness(definition)
    if adapt_artifact_ids and target_status not in {"pilot", "approved"}:
        raise ValidationError("Adapt Artifacts may be bound only to pilot or approval transitions.")
    evidence_bindings = _validated_evidence_bindings(
        db,
        vertical_id=row.id,
        definition_revision=current.version,
        definition=definition,
        expected_definition_checksum=current.definition_checksum,
        artifact_ids=adapt_artifact_ids,
    )
    blockers = readiness["blockersByLifecycle"].get(target_status, [])
    if target_status in {"pilot", "approved"} and evidence_bindings:
        blockers = [item for item in blockers if item["key"] != "runtime_evidence"]
    if blockers:
        raise ValidationError(
            f"Vertical cannot enter '{target_status}'. Missing: "
            + "; ".join(item["detail"] for item in blockers)
        )
    if target_status in {"pilot", "approved"} and not evidence_bindings:
        raise ValidationError(f"Vertical lifecycle '{target_status}' requires validated Adapt Evidence.")
    revision = _create_revision(
        db,
        vertical=row,
        definition=definition,
        version=expected_version + 1,
        lifecycle_status=target_status,
        actor_user_id=actor_user_id,
        change_summary=change_summary,
        evidence_bindings=evidence_bindings,
    )
    create_audit_event(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        action="platform.vertical_definition.transitioned",
        subject_type="vertical_definition",
        subject_id=row.id,
        metadata_json={
            "verticalKey": row.vertical_key,
            "fromStatus": current.lifecycle_status,
            "toStatus": target_status,
            "version": revision.version,
            "checksum": revision.definition_checksum,
            "evidenceBindings": evidence_bindings,
        },
    )
    db.commit()
    return _serialize(row, revision)
