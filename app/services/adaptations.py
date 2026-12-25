from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import SessionContext
from app.db.models import (
    AdaptationArtifactModel,
    AdaptationCapabilityGapModel,
    AdaptationProjectModel,
    AdaptationTaskModel,
    OperationalJobModel,
    TenantModel,
)
from app.repositories import platform as platform_repository
from app.schemas.adaptations import AdaptationProjectCreate
from app.services.errors import ConflictError, NotFoundError
from app.services.kcp_canonical import canonical_checksum
from app.services.operations import sanitize


PLATFORM_ROLES = {"platform_owner", "platform_admin", "super_admin"}
AGENCY_ROLES = {"agency", "agency_admin", "agency_owner"}
CALIBRATION_CAPABILITY = "adaptation.calibration.inspect"
REMEDIATION_PROPOSE_CAPABILITY = "adaptation.remediation.propose"
REMEDIATION_APPLY_CAPABILITY = "adaptation.remediation.apply"
ADAPT_REPORT_CAPABILITY = "business.synchronization.adapt_report.ingest"
ADAPT_DIAGNOSIS_CAPABILITY = "business.synchronization.adapt_diagnosis.ingest"
ANALYZER_GAP_PREFIX = "kalp_adapt."
WEBSITE_PLAN_CONTRACT_VERSION = "1.4.0"
WEBSITE_RUNTIME_CONTRACT_VERSION = "1.1.0"
REQUIRED_FRONTEND_FEATURE_KEYS = {
    "canonical_primary_locale",
    "role_aware_admin_bar",
    "page_comments",
    "inline_content_editing",
    "checkout_account_login",
}
ADAPTATION_STORAGE_CONTRACT = {
    "adaptation_projects": {"id", "tenant_id", "summary_json", "version"},
    "adaptation_artifacts": {"id", "project_id", "artifact_type", "status", "checksum", "source_revision", "evidence_ref"},
    "adaptation_capability_gaps": {"id", "project_id", "code", "status", "evidence_refs", "resolution_json"},
    "adaptation_tasks": {"id", "project_id", "gap_id", "dedupe_key", "status", "source_report_checksum", "source_revision"},
    "operational_jobs": {"id", "job_key", "tenant_id", "capability", "status", "result_json", "evidence_refs"},
}


def adaptation_storage_readiness(db: Session) -> dict[str, Any]:
    """Read-only, narrow readiness check for Adaptation-owned SQL persistence."""
    inspector = inspect(db.get_bind())
    tables = set(inspector.get_table_names())
    results = []
    ready = True
    for table, required_columns in ADAPTATION_STORAGE_CONTRACT.items():
        exists = table in tables
        columns = {item["name"] for item in inspector.get_columns(table)} if exists else set()
        missing = sorted(required_columns - columns)
        table_ready = exists and not missing
        ready = ready and table_ready
        results.append({"structure": table, "authority": "BUSINESS_CORE_POSTGRES", "ready": table_ready, "missingFields": missing})
    results.append({"structure": "tenant_mongodb", "authority": "NOT_USED_BY_ADAPT_EVIDENCE", "ready": True, "missingFields": [], "detail": "Adapt reports, artifacts, gaps, tasks and run history remain relational; no tenant Mongo collection is required."})
    return {"schemaVersion": "kalp-adaptation-storage-readiness/v1", "ready": ready, "structures": results}
PAGE_AUTHORITY_CLASSIFICATIONS = (
    "AUTHORITATIVE_API",
    "REPOSITORY_AUTHORED_CONTENT",
    "STATIC_SAMPLE_OR_FALLBACK",
    "DISCONNECTED",
    "MISSING",
    "BROKEN",
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _repository_name(repository_url: str) -> str:
    return (
        repository_url.rstrip("/")
        .rsplit("/", 1)[-1]
        .removesuffix(".git")
        .strip()
        .lower()
    )


def _finding_owner(category: str, classification: str) -> str:
    normalized_category = category.strip().lower()
    if normalized_category == "privacy":
        return "Business Owner + Privacy Reviewer"
    if normalized_category in {"accessibility", "a11y"}:
        return "Accessibility QA"
    if normalized_category in {"ecommerce", "commerce"}:
        return "Commerce Engineering"
    if normalized_category in {"publication", "publishing"}:
        return "Business Owner + Publishing Authority"
    if classification == "OWNER_DECLARATION_REQUIRED":
        return "Business Owner"
    return "Platform Engineering"


def _finding_progress(
    classification: str,
    *,
    earned_points: float,
    possible_points: float,
    resolved: bool = False,
) -> dict[str, Any]:
    if resolved:
        return {"state": "resolved", "label": "No longer reported", "percentage": 100}
    states = {
        "OWNER_DECLARATION_REQUIRED": (
            "waiting_on_business",
            "Business declaration required",
        ),
        "RUNTIME_VERIFICATION_REQUIRED": (
            "verification_required",
            "Runtime evidence required",
        ),
        "MISSING_EVIDENCE": ("evidence_required", "Evidence required"),
        "EXECUTION_BLOCKED": (
            "blocked_by_execution",
            "Analyzer execution blocked",
        ),
        "EVALUATOR_ERROR": (
            "needs_analyzer_repair",
            "Analyzer/evidence repair required",
        ),
        "CONFIRMED_FAILURE": (
            "remediation_required",
            "Engineering remediation required",
        ),
    }
    state, label = states.get(
        classification,
        ("action_required", "Review required"),
    )
    percentage = (
        round(max(0.0, min(1.0, earned_points / possible_points)) * 100)
        if possible_points > 0
        else 0
    )
    return {"state": state, "label": label, "percentage": percentage}


def _reconcile_analyzer_findings(
    db: Session,
    *,
    project: AdaptationProjectModel,
    job: OperationalJobModel,
    findings: list[Any],
    observed_at: datetime,
    report_checksum: str | None = None,
    source_revision: str | None = None,
) -> None:
    existing = list(
        db.scalars(
            select(AdaptationCapabilityGapModel).where(
                AdaptationCapabilityGapModel.project_id == project.id,
                AdaptationCapabilityGapModel.code.like(
                    f"{ANALYZER_GAP_PREFIX}%"
                ),
            )
        )
    )
    existing_by_code = {item.code: item for item in existing}
    observed_codes: set[str] = set()

    for raw in findings[:100]:
        if not isinstance(raw, dict):
            continue
        raw_rule_id = str(raw.get("ruleId") or "").strip()[:80]
        rule_id = re.sub(r"[^A-Za-z0-9_.-]", "-", raw_rule_id)
        if not rule_id:
            continue
        code = f"{ANALYZER_GAP_PREFIX}{rule_id}"
        observed_codes.add(code)
        category = str(raw.get("category") or "adaptation").strip().lower()[:80]
        classification = str(raw.get("auditClassification") or "REVIEW_REQUIRED").strip().upper()[:80]
        earned_points = float(raw.get("earnedPoints") or 0)
        possible_points = float(raw.get("possiblePoints") or 0)
        evidence_refs = list(
            dict.fromkeys(
                [
                    *[
                        str(item)[:500]
                        for item in (raw.get("evidenceIds") or [])
                        if item
                    ],
                    *[
                        str(item)[:500]
                        for item in (job.evidence_refs or [])
                        if item
                    ],
                ]
            )
        )[:30]
        metadata = {
            "source": "kalp-adapt",
            "findingId": str(raw.get("findingId") or "")[:160],
            "ruleId": rule_id,
            "claim": str(raw.get("claim") or "Adaptation requirement")[:1000],
            "evaluationState": str(raw.get("evaluationState") or "")[:80],
            "auditClassification": classification,
            "releaseBlocking": bool(raw.get("releaseBlocking")),
            "hardGate": bool(raw.get("hardGate")),
            "affectedPaths": [
                str(item)[:500] for item in (raw.get("affectedPaths") or [])
            ][:30],
            "remediationKey": str(
                raw.get("remediationKey") or "review-analyzer-finding"
            )[:160],
            "earnedPoints": earned_points,
            "possiblePoints": possible_points,
            "progress": _finding_progress(
                classification,
                earned_points=earned_points,
                possible_points=possible_points,
            ),
            "observedJobId": job.id,
            "lastObservedAt": observed_at.isoformat(),
        }
        gap = existing_by_code.get(code)
        if gap is None:
            gap = AdaptationCapabilityGapModel(project_id=project.id, code=code)
        gap.category = category
        gap.severity = str(raw.get("severity") or "MAJOR").strip().lower()[:24]
        gap.title = f"{rule_id}: {metadata['claim']}"[:255]
        gap.detail = str(
            raw.get("message") or "Review analyzer evidence."
        )[:4000]
        gap.owner_workstream = _finding_owner(category, classification)
        gap.status = "open"
        gap.evidence_refs = evidence_refs
        gap.resolution_json = metadata
        db.add(gap)
        db.flush()
        task = db.scalar(
            select(AdaptationTaskModel).where(
                AdaptationTaskModel.project_id == project.id,
                AdaptationTaskModel.dedupe_key == code,
            )
        )
        affected_paths = metadata["affectedPaths"]
        route = next(
            (
                item
                for item in affected_paths
                if "/page." in item or item.endswith("page.tsx")
            ),
            None,
        )
        task_type = (
            "seo_remediation"
            if category == "seo" or re.search(r"seo|metadata|sitemap|robots|canonical", code, re.I)
            else "page_remediation"
            if route
            else "code_remediation"
        )
        activity = {
            "at": observed_at.isoformat(),
            "type": "finding_observed",
            "actor": "kalp-adapt",
            "message": "Fresh Adapt evidence confirmed this task remains open.",
            "evidenceRefs": evidence_refs,
        }
        if task is None:
            task = AdaptationTaskModel(
                project_id=project.id,
                gap_id=gap.id,
                dedupe_key=code,
                task_type=task_type,
                title=gap.title,
                business_summary=gap.detail,
                developer_detail=str(metadata["claim"]),
                priority=gap.severity,
                status="ready",
                page_key=route,
                route=route,
                source_report_checksum=report_checksum,
                source_revision=source_revision,
                scope_json={
                    "allowedPaths": affected_paths,
                    "verificationCommands": ["kalp-adapt bridge-check . --json"],
                    "remediationKey": metadata["remediationKey"],
                },
                evidence_json={"findingId": metadata["findingId"], "evidenceRefs": evidence_refs},
                activity_json=[activity],
            )
        else:
            if task.status == "completed":
                task.status = "ready"
                task.completed_at = None
                activity["type"] = "finding_reopened"
                activity["message"] = (
                    "Fresh Adapt evidence reports the finding again; the task was reopened."
                )
            task.gap_id = gap.id
            task.title = gap.title
            task.business_summary = gap.detail
            task.developer_detail = str(metadata["claim"])
            task.priority = gap.severity
            task.task_type = task_type
            task.page_key = route
            task.route = route
            task.source_report_checksum = report_checksum or task.source_report_checksum
            task.source_revision = source_revision or task.source_revision
            task.scope_json = {
                **(task.scope_json or {}),
                "allowedPaths": affected_paths,
                "remediationKey": metadata["remediationKey"],
            }
            task.activity_json = [*(task.activity_json or []), activity][-100:]
            task.version += 1
        db.add(task)

    for gap in existing:
        if gap.code in observed_codes or gap.status != "open":
            continue
        metadata = dict(gap.resolution_json or {})
        metadata.update(
            {
                "resolvedByJobId": job.id,
                "resolvedAt": observed_at.isoformat(),
                "resolutionReason": "no_longer_reported",
                "progress": _finding_progress(
                    str(metadata.get("auditClassification") or ""),
                    earned_points=float(metadata.get("earnedPoints") or 0),
                    possible_points=float(metadata.get("possiblePoints") or 0),
                    resolved=True,
                ),
            }
        )
        gap.status = "resolved"
        gap.resolution_json = metadata
        db.add(gap)
        task = db.scalar(
            select(AdaptationTaskModel).where(
                AdaptationTaskModel.project_id == project.id,
                AdaptationTaskModel.dedupe_key == gap.code,
            )
        )
        if task and task.status not in {"completed", "superseded"}:
            task.status = "completed"
            task.completed_at = observed_at
            task.source_report_checksum = report_checksum or task.source_report_checksum
            task.source_revision = source_revision or task.source_revision
            task.activity_json = [
                *(task.activity_json or []),
                {
                    "at": observed_at.isoformat(),
                    "type": "completed_by_recalibration",
                    "actor": "kalp-adapt",
                    "message": "Fresh Adapt evidence no longer reports the originating finding.",
                    "evidenceRefs": list(job.evidence_refs or []),
                },
            ][-100:]
            task.version += 1
            db.add(task)


def _job_belongs_to_project(
    job: OperationalJobModel, project: AdaptationProjectModel
) -> bool:
    result = job.result_json or {}
    if job.capability in {CALIBRATION_CAPABILITY, REMEDIATION_PROPOSE_CAPABILITY, REMEDIATION_APPLY_CAPABILITY}:
        return result.get("projectId") == project.id
    artifact = result.get("report") or result.get("diagnosis") or {}
    target = artifact.get("target") or {}
    report_repo = str(target.get("repository") or "").strip().lower()
    project_repo = _repository_name(project.source_repository_url)
    return (
        report_repo == project_repo
        or report_repo in project_repo
        or project_repo in report_repo
        or not report_repo
    )


def _stages() -> list[dict[str, Any]]:
    return [
        {
            "key": "intake",
            "label": "Existing business registered",
            "status": "complete",
            "percentage": 5,
            "detail": "Tenant and read-only source intent are recorded.",
        },
        {
            "key": "source_snapshot",
            "label": "Source snapshot",
            "status": "pending",
            "percentage": 15,
            "detail": "Waiting for an allowlisted Operations worker.",
        },
        {
            "key": "repository_analysis",
            "label": "Repository analysis",
            "status": "pending",
            "percentage": 30,
            "detail": "Kalp Adapt has not attached a governed report yet.",
        },
        {
            "key": "business_understanding",
            "label": "Business understanding",
            "status": "pending",
            "percentage": 45,
            "detail": "Waiting for governed discovery evidence.",
        },
        {
            "key": "data_mapping",
            "label": "Data mapping",
            "status": "pending",
            "percentage": 60,
            "detail": "No source data mapping has been approved.",
        },
        {
            "key": "target_stabilization",
            "label": "Target stabilization",
            "status": "pending",
            "percentage": 80,
            "detail": "No isolated target patch is approved.",
        },
        {
            "key": "compatibility_gate",
            "label": "Compatibility gate",
            "status": "pending",
            "percentage": 95,
            "detail": "Candidate evidence is incomplete.",
        },
    ]


def _tenant_for_session(
    db: Session, session: SessionContext, tenant_id: str
) -> TenantModel:
    tenant = platform_repository.get_tenant_by_id(db, tenant_id)
    if tenant is None:
        tenant = platform_repository.get_tenant_by_slug(db, tenant_id)
    if tenant is None:
        raise NotFoundError("The selected business tenant was not found.")
    if session.role in PLATFORM_ROLES:
        return tenant
    if session.role in AGENCY_ROLES and session.agency_id == tenant.agency_id:
        return tenant
    if session.tenant_id in {tenant.id, tenant.slug}:
        return tenant
    raise NotFoundError("The adaptation project was not found in this scope.")


def _project_for_session(
    db: Session, session: SessionContext, project_id: str
) -> AdaptationProjectModel:
    project = db.get(AdaptationProjectModel, project_id)
    if project is None:
        raise NotFoundError("Adaptation project not found.")
    _tenant_for_session(db, session, project.tenant_id)
    return project


def create_project(
    db: Session,
    *,
    session: SessionContext,
    payload: AdaptationProjectCreate,
) -> dict[str, Any]:
    if not payload.consentReadOnly:
        raise ConflictError("Read-only source analysis consent is required.")
    tenant = _tenant_for_session(db, session, payload.tenantId)
    project = AdaptationProjectModel(
        tenant_id=str(tenant.id),
        business_name=payload.businessName.strip(),
        source_repository_url=payload.repositoryUrl,
        source_branch=payload.branch.strip(),
        source_website_url=payload.websiteUrl,
        repository_connection_ref=payload.repositoryConnectionRef,
        data_source_mode=payload.dataSourceMode,
        status="adaptation_pending",
        current_stage="intake",
        progress_percentage=5,
        consent_read_only=True,
        created_by=str(session.user_id or "system"),
        owner_email=payload.ownerEmail,
        calibration_policy_json={
            "mode": "manual",
            "enabled": True,
            "triggerOnSourceRevisionChange": True,
            "futureCadence": "not_configured",
        },
        stage_state_json=_stages(),
        summary_json={
            "evidenceState": "candidate",
            "sourceMutationAllowed": False,
            "targetMutationAllowed": False,
            "createdAt": _now(),
        },
    )
    db.add(project)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(
            "This tenant and source repository already have an adaptation project."
        ) from exc

    gap = AdaptationCapabilityGapModel(
        project_id=project.id,
        code="operations.adapt_worker_unavailable",
        category="platform_capability_gap",
        severity="high",
        title="Adapt execution worker is not connected",
        detail=(
            "The project is visible and controllable, but repository acquisition "
            "and analysis execution remain unavailable until the bounded Operations worker is enabled."
        ),
        owner_workstream="Kalp Operations",
        status="open",
        evidence_refs=[],
    )
    db.add(gap)
    db.commit()
    db.refresh(project)
    return serialize_project(db, project, include_detail=True)


def list_projects(db: Session, *, session: SessionContext) -> list[dict[str, Any]]:
    query = select(AdaptationProjectModel).order_by(
        AdaptationProjectModel.updated_at.desc()
    )
    if session.role in AGENCY_ROLES:
        tenant_ids = select(TenantModel.id).where(TenantModel.agency_id == session.agency_id)
        query = query.where(AdaptationProjectModel.tenant_id.in_(tenant_ids))
    elif session.role not in PLATFORM_ROLES:
        tenant = _tenant_for_session(db, session, str(session.tenant_id or ""))
        query = query.where(AdaptationProjectModel.tenant_id == tenant.id)
    return [
        serialize_project(db, item, include_detail=False)
        for item in db.scalars(query)
    ]


def get_project(
    db: Session, *, session: SessionContext, project_id: str
) -> dict[str, Any]:
    return serialize_project(
        db, _project_for_session(db, session, project_id), include_detail=True
    )


def update_owner_inputs(
    db: Session,
    *,
    session: SessionContext,
    project_id: str,
    inputs: dict[str, Any],
) -> dict[str, Any]:
    """Persist owner declarations without changing analyzer evidence or score."""
    project = _project_for_session(db, session, project_id)
    summary = dict(project.summary_json or {})
    summary["ownerInputs"] = {
        **sanitize(inputs),
        "profileSchemaVersion": "adaptation-profile/v1",
        "recordedAt": _now(),
        "recordedBy": str(session.user_id or "system"),
        "scoreAuthority": "kalp-adapt-only",
    }
    project.summary_json = summary
    policy = dict(project.calibration_policy_json or {})
    policy["futureCadence"] = str(inputs.get("notificationCadence") or "manual")
    project.calibration_policy_json = policy
    project.version += 1
    db.add(project)
    db.commit()
    db.refresh(project)
    return serialize_project(db, project, include_detail=True)


def create_intelligence_proposal(
    db: Session,
    *,
    session: SessionContext,
    project_id: str,
    objective: str,
) -> dict[str, Any]:
    from app.services.adaptation_intelligence import generate_proposal

    project = _project_for_session(db, session, project_id)
    serialized = serialize_project(db, project, include_detail=True)
    context = {
        "contractVersion": "kalp-adaptation-intelligence/v1",
        "objective": objective,
        "business": {
            "name": serialized["businessName"],
            "tenant": serialized["tenant"],
            "ownerInputs": serialized.get("ownerInputs") or {},
        },
        "deterministicEvidence": {
            "adapt": serialized["adapt"],
            "evidenceState": serialized["evidenceState"],
            "stages": serialized.get("stages") or [],
            "inbox": (serialized.get("calibrationInbox") or [])[:30],
        },
        "constraints": {
            "scoreAuthority": "kalp-adapt-only",
            "productionMutationAllowed": False,
            "proposalRequiresApproval": True,
        },
    }
    
    proposal = generate_proposal(context)
    proposal.update(
        {
            "objective": objective,
            "generatedAt": _now(),
            "projectVersion": project.version,
        }
    )
    summary = dict(project.summary_json or {})
    summary["latestIntelligenceProposal"] = sanitize(proposal)
    project.summary_json = summary
    project.version += 1
    db.add(project)
    db.commit()
    db.refresh(project)
    return serialize_project(db, project, include_detail=True)


def request_calibration(
    db: Session,
    *,
    session: SessionContext,
    project_id: str,
    idempotency_key: str,
    reason: str,
    target_url: str | None,
    checks: list[str],
) -> tuple[dict[str, Any], bool]:
    project = _project_for_session(db, session, project_id)
    tenant = _tenant_for_session(db, session, project.tenant_id)
    job_key = f"adaptation-calibration:{project.id}:{idempotency_key}"
    existing = db.scalar(
        select(OperationalJobModel).where(OperationalJobModel.job_key == job_key)
    )
    if existing:
        return serialize_project(db, project, include_detail=True), True

    job = OperationalJobModel(
        job_key=job_key,
        category="adaptation_calibration",
        capability=CALIBRATION_CAPABILITY,
        risk_class="R0",
        status="queued",
        scope_type="tenant",
        tenant_id=project.tenant_id,
        requested_by=str(session.user_id or "system"),
        result_json={
            "projectId": project.id,
            "tenantId": project.tenant_id,
            "tenantSlug": tenant.slug,
            "businessBinding": {
                "tenantId": project.tenant_id,
                "tenantSlug": tenant.slug,
                "projectId": project.id,
            },
            # Plans evolve as Adapt learns new frontend capability families.
            # Runtime Evidence remains independently versioned and immutable.
            "websitePlanContractVersion": WEBSITE_PLAN_CONTRACT_VERSION,
            "websiteRuntimeContractVersion": WEBSITE_RUNTIME_CONTRACT_VERSION,
            "websiteContractVersion": WEBSITE_RUNTIME_CONTRACT_VERSION,
            "repository": project.source_repository_url,
            "branch": project.source_branch,
            "reason": reason,
            "targetUrl": target_url or project.source_website_url,
            "checks": checks,
            "readOnly": True,
            "executionAvailability": "worker_not_connected",
        },
        evidence_refs=[],
        correlation_id=f"adaptation:{project.id}:{idempotency_key[:16]}",
    )
    project.status = "calibration_queued"
    project.current_stage = "source_snapshot"
    project.progress_percentage = max(project.progress_percentage, 10)
    project.version += 1
    stages = list(project.stage_state_json or _stages())
    for stage in stages:
        if stage.get("key") == "source_snapshot":
            stage.update(
                {
                    "status": "queued",
                    "detail": "Read-only calibration is queued; Operations worker is not connected.",
                }
            )
    project.stage_state_json = stages
    db.add(job)
    db.add(project)
    db.commit()
    db.refresh(project)
    return serialize_project(db, project, include_detail=True), False


def import_candidate_evidence(
    db: Session,
    *,
    session: SessionContext,
    project_id: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Persist a checksum-bound local report and optionally reconcile it by explicit consent."""
    readiness = adaptation_storage_readiness(db)
    if not readiness["ready"]:
        raise ConflictError("Adaptation persistence is not ready; import is blocked before any write.")
    project = _project_for_session(db, session, project_id)
    raw_report = payload["canonicalReport"]
    supplied_checksum = str(payload["canonicalReportChecksum"])
    calculated_checksum = "sha256:" + hashlib.sha256(
        json.dumps(raw_report, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    if supplied_checksum != calculated_checksum:
        raise ConflictError("The Kalp Adapt canonical report checksum does not match its content.")
    report = sanitize(raw_report)

    target = report.get("target") or {}
    if str(target.get("repository") or "").strip().lower() != _repository_name(
        project.source_repository_url
    ):
        raise ConflictError("The Adapt report repository does not match the selected project.")
    if str(target.get("branch") or "") != project.source_branch:
        raise ConflictError("The Adapt report branch does not match the selected project.")
    if target.get("dirty") is not False:
        raise ConflictError("Only evidence from a clean immutable source revision can be imported.")
    if not target.get("commit") or not target.get("checksum"):
        raise ConflictError("The Adapt report is missing immutable source revision evidence.")

    job_key = f"adapt-evidence:{project.id}:{supplied_checksum}"
    existing = db.scalar(
        select(OperationalJobModel).where(OperationalJobModel.job_key == job_key)
    )
    if existing:
        return serialize_project(db, project, include_detail=True), True

    analyzer = report.get("analyzer") or {}
    ruleset = report.get("ruleset") or {}
    score = report.get("overallScore")
    if not isinstance(score, (int, float)) or not 0 <= score <= 100:
        raise ConflictError("The Adapt report does not contain a valid compatibility score.")
    projection = {
        "status": "candidate",
        "score": round(float(score), 1),
        "decision": str(report.get("decision") or "unknown"),
        "analyzerVersion": str(analyzer.get("version") or "unknown"),
        "rulesetVersion": str(ruleset.get("version") or "unknown"),
        "reportVersion": str(report.get("reportVersion") or "unknown"),
        "reportChecksum": supplied_checksum,
        "target": sanitize(target),
        "ingestedAt": _now(),
    }
    reconcile = bool(payload.get("reconcileFindings"))
    job = OperationalJobModel(
        job_key=job_key,
        category="adapt_report_candidate",
        capability=ADAPT_REPORT_CAPABILITY,
        risk_class="R0",
        status="succeeded",
        scope_type="tenant",
        tenant_id=project.tenant_id,
        requested_by=str(session.user_id or "system"),
        result_json={
            "projectId": project.id,
            "tenantId": project.tenant_id,
            "report": projection,
            "canonicalReport": report,
            "evidenceImport": {
                "state": "validated_reconciled" if reconcile else "validated_candidate",
                "sourceLabel": payload.get("sourceLabel"),
                "reconcileFindings": reconcile,
                "importedAt": projection["ingestedAt"],
            },
        },
        evidence_refs=[supplied_checksum],
        correlation_id=f"adapt-evidence:{project.id}:{supplied_checksum[7:19]}",
    )
    db.add(job)
    db.flush()
    db.add(
        AdaptationArtifactModel(
            project_id=project.id,
            artifact_type="adapt_report_candidate",
            status="validated_reconciled" if reconcile else "validated_candidate",
            checksum=supplied_checksum,
            source_revision=str(target["commit"]),
            evidence_ref=supplied_checksum,
            metadata_json={
                "jobId": job.id,
                "sourceLabel": payload.get("sourceLabel"),
                "sourceChecksum": target.get("checksum"),
                "reconcileFindings": reconcile,
            },
            created_by=str(session.user_id or "system"),
        )
    )
    summary = dict(project.summary_json or {})
    summary.update({"evidenceState": "candidate", "adapt": projection})
    project.summary_json = summary
    project.last_calibrated_at = datetime.now(UTC)
    project.version += 1
    db.add(project)

    if reconcile:
        hard_gate_ids = {
            str(item.get("ruleId"))
            for item in (report.get("hardGates") or [])
            if item.get("blocked") is True
        }
        findings: list[dict[str, Any]] = []
        for item in report.get("ruleResults") or []:
            finding = item.get("finding") or {}
            if not finding or item.get("evaluationState") == "PASS":
                continue
            rule_id = str(item.get("ruleId") or "")
            release_blocking = item.get("releaseBlocking") or {}
            findings.append({
                "findingId": f"{supplied_checksum}:{rule_id}",
                "ruleId": rule_id,
                "category": str(item.get("category") or rule_id.split("-")[1] if "-" in rule_id else "adaptation"),
                "severity": finding.get("severity"),
                "message": finding.get("message"),
                "claim": finding.get("message") or rule_id,
                "remediationKey": finding.get("remediationKey"),
                "affectedPaths": finding.get("affectedPaths") or [],
                "evidenceIds": finding.get("evidenceIds") or [],
                "evaluationState": item.get("evaluationState"),
                "auditClassification": item.get("auditClassification"),
                "releaseBlocking": bool(release_blocking.get("blocked")),
                "hardGate": rule_id in hard_gate_ids,
                "earnedPoints": item.get("earnedPoints"),
                "possiblePoints": item.get("possiblePoints"),
            })
        _reconcile_analyzer_findings(
            db,
            project=project,
            job=job,
            findings=findings,
            observed_at=datetime.now(UTC),
            report_checksum=supplied_checksum,
            source_revision=str(target["commit"]),
        )
    db.commit()
    db.refresh(project)
    return serialize_project(db, project, include_detail=True), False


def sync_local_calibration(
    db: Session,
    *,
    session: SessionContext,
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Persist and reconcile a local manual calibration report, page plan, and website capability plan."""
    readiness = adaptation_storage_readiness(db)
    if not readiness["ready"]:
        raise ConflictError("Adaptation persistence is not ready; sync is blocked before any write.")

    project = _project_for_session(db, session, project_id)
    raw_report = payload["canonicalReport"]
    supplied_checksum = str(payload["canonicalReportChecksum"])
    calculated_checksum = "sha256:" + hashlib.sha256(
        json.dumps(raw_report, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    if supplied_checksum != calculated_checksum:
        raise ConflictError("The Kalp Adapt canonical report checksum does not match its content.")
    report = sanitize(raw_report)

    target = report.get("target") or {}
    report_repo = str(target.get("repository") or "").strip().lower()
    project_repo = _repository_name(project.source_repository_url)
    repo_matches = (
        report_repo == project_repo
        or report_repo in project_repo
        or project_repo in report_repo
        or not report_repo
    )
    if not repo_matches:
        raise ConflictError("The Adapt report repository does not match the selected project.")

    report_branch = str(target.get("branch") or "").strip()
    branch_matches = (
        report_branch == project.source_branch
        or report_branch in ("UNKNOWN", "UNVERSIONED", "")
        or not project.source_branch
    )
    if not branch_matches:
        raise ConflictError("The Adapt report branch does not match the selected project.")

    job_key = f"adapt-evidence:{project.id}:{supplied_checksum}"
    existing = db.scalar(
        select(OperationalJobModel).where(OperationalJobModel.job_key == job_key)
    )
    if existing:
        return serialize_project(db, project, include_detail=True)

    analyzer = report.get("analyzer") or {}
    ruleset = report.get("ruleset") or {}
    score = report.get("overallScore")
    if not isinstance(score, (int, float)) or not 0 <= score <= 100:
        raise ConflictError("The Adapt report does not contain a valid compatibility score.")

    projection = {
        "status": "connected",
        "score": round(float(score), 1),
        "decision": str(report.get("decision") or "unknown"),
        "analyzerVersion": str(analyzer.get("version") or "unknown"),
        "rulesetVersion": str(ruleset.get("version") or "unknown"),
        "reportVersion": str(report.get("reportVersion") or "unknown"),
        "reportChecksum": supplied_checksum,
        "target": sanitize(target),
        "ingestedAt": _now(),
        "message": report.get("nextAction") or "Review the candidate analyzer evidence before proceeding.",
    }

    reconcile = bool(payload.get("reconcileFindings", True))
    job = OperationalJobModel(
        job_key=job_key,
        category="adapt_report_candidate",
        capability=ADAPT_REPORT_CAPABILITY,
        risk_class="R0",
        status="succeeded",
        scope_type="tenant",
        tenant_id=project.tenant_id,
        requested_by=str(session.user_id or "system"),
        result_json={
            "projectId": project.id,
            "tenantId": project.tenant_id,
            "report": projection,
            "canonicalReport": report,
            "evidenceImport": {
                "state": "validated_reconciled" if reconcile else "validated_candidate",
                "sourceLabel": payload.get("sourceLabel", "local-adapt-run"),
                "reconcileFindings": reconcile,
                "importedAt": projection["ingestedAt"],
            },
        },
        evidence_refs=[supplied_checksum],
        correlation_id=f"adapt-evidence:{project.id}:{supplied_checksum[7:19]}",
    )
    db.add(job)
    db.flush()

    db.add(
        AdaptationArtifactModel(
            project_id=project.id,
            artifact_type="adapt_report_candidate",
            status="validated_reconciled" if reconcile else "validated_candidate",
            checksum=supplied_checksum,
            source_revision=str(target.get("commit") or ""),
            evidence_ref=supplied_checksum,
            metadata_json={
                "jobId": job.id,
                "sourceLabel": payload.get("sourceLabel", "local-adapt-run"),
                "sourceChecksum": target.get("checksum"),
                "reconcileFindings": reconcile,
            },
            created_by=str(session.user_id or "system"),
        )
    )

    summary = dict(project.summary_json or {})
    summary.update({
        "evidenceState": "candidate",
        "adapt": projection,
    })

    page_plan = sanitize(payload.get("pagePlan"))
    if page_plan:
        summary["pagePlan"] = page_plan
        db.add(
            AdaptationArtifactModel(
                project_id=project.id,
                artifact_type="single_page_plan",
                status="candidate",
                checksum=supplied_checksum,
                source_revision=str(target.get("commit") or ""),
                evidence_ref=supplied_checksum,
                metadata_json={
                    "jobId": job.id,
                    "artifactStatus": page_plan.get("artifactStatus"),
                    "page": page_plan.get("page"),
                    "sectionCount": len(page_plan.get("sections") or []),
                },
                created_by=str(session.user_id or "system"),
            )
        )

    website_capability_plan = sanitize(payload.get("websiteCapabilityPlan"))
    if website_capability_plan:
        summary["websiteCapabilityPlan"] = website_capability_plan
        db.add(
            AdaptationArtifactModel(
                project_id=project.id,
                artifact_type="website_capability_plan",
                status="candidate",
                checksum=supplied_checksum,
                source_revision=str(target.get("commit") or ""),
                evidence_ref=supplied_checksum,
                metadata_json={
                    "jobId": job.id,
                    "owner": website_capability_plan.get("owner"),
                    "capabilitiesCount": len(website_capability_plan.get("capabilities") or []),
                },
                created_by=str(session.user_id or "system"),
            )
        )

    technical_diagnosis = sanitize(payload.get("technicalDiagnosis"))
    if technical_diagnosis:
        diag_data = {
            **technical_diagnosis,
            "sourceReportChecksum": supplied_checksum,
            "target": sanitize(target),
        }
        diag_checksum = "sha256:" + hashlib.sha256(
            json.dumps(diag_data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()
        
        diag_job_key = f"adapt-diagnosis:{project.id}:{diag_checksum}"
        existing_diag = db.scalar(
            select(OperationalJobModel).where(OperationalJobModel.job_key == diag_job_key)
        )
        if not existing_diag:
            diag_job = OperationalJobModel(
                job_key=diag_job_key,
                category="adapt_diagnosis",
                capability=ADAPT_DIAGNOSIS_CAPABILITY,
                risk_class="R0",
                status="succeeded",
                scope_type="tenant",
                tenant_id=project.tenant_id,
                requested_by=str(session.user_id or "system"),
                result_json={
                    "diagnosis": {
                        **diag_data,
                        "diagnosisChecksum": diag_checksum,
                        "ingestedAt": _now(),
                    },
                    "execution": {
                        "received": True,
                        "derivedOnly": True,
                        "scoreAuthority": False,
                    },
                },
                evidence_refs=[supplied_checksum, diag_checksum],
                correlation_id=f"adapt-diag:{project.id}:{diag_checksum[7:19]}",
            )
            db.add(diag_job)

    project.summary_json = summary
    project.status = "calibration_evidence_received"
    project.current_stage = "repository_analysis"
    project.progress_percentage = max(project.progress_percentage, 30)
    project.last_calibrated_at = datetime.now(UTC)
    project.version += 1
    db.add(project)

    if reconcile:
        hard_gate_ids = {
            str(item.get("ruleId"))
            for item in (report.get("hardGates") or [])
            if item.get("blocked") is True
        }
        findings: list[dict[str, Any]] = []
        for item in report.get("ruleResults") or []:
            finding = item.get("finding") or {}
            if not finding or item.get("evaluationState") == "PASS":
                continue
            rule_id = str(item.get("ruleId") or "")
            release_blocking = item.get("releaseBlocking") or {}
            findings.append({
                "findingId": f"{supplied_checksum}:{rule_id}",
                "ruleId": rule_id,
                "category": str(item.get("category") or rule_id.split("-")[1] if "-" in rule_id else "adaptation"),
                "severity": finding.get("severity"),
                "message": finding.get("message"),
                "claim": finding.get("message") or rule_id,
                "remediationKey": finding.get("remediationKey"),
                "affectedPaths": finding.get("affectedPaths") or [],
                "evidenceIds": finding.get("evidenceIds") or [],
                "evaluationState": item.get("evaluationState"),
                "auditClassification": item.get("auditClassification"),
                "releaseBlocking": bool(release_blocking.get("blocked")),
                "hardGate": rule_id in hard_gate_ids,
                "earnedPoints": item.get("earnedPoints"),
                "possiblePoints": item.get("possiblePoints"),
            })
        _reconcile_analyzer_findings(
            db,
            project=project,
            job=job,
            findings=findings,
            observed_at=datetime.now(UTC),
            report_checksum=supplied_checksum,
            source_revision=str(target.get("commit") or ""),
        )

    db.commit()
    db.refresh(project)
    return serialize_project(db, project, include_detail=True)
def request_remediation(
    db: Session,
    *,
    session: SessionContext,
    project_id: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    project = _project_for_session(db, session, project_id)
    tenant = _tenant_for_session(db, session, project.tenant_id)
    summary = project.summary_json or {}
    adapt = summary.get("adapt") or {}
    plan = summary.get("websiteCapabilityPlan") or {}
    target = adapt.get("target") or {}
    report_checksum = str(adapt.get("reportChecksum") or "")
    source_checksum = str((plan.get("target") or {}).get("checksum") or "")
    base_commit = str(target.get("commit") or "")
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", report_checksum):
        raise ConflictError("An immutable Adapt report is required before remediation.")
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", source_checksum):
        raise ConflictError("A source-checksum-bound Website Capability Plan is required.")
    if not re.fullmatch(r"[a-f0-9]{40}", base_commit) or target.get("dirty") is not False:
        raise ConflictError("Remediation requires a clean, immutable 40-character base commit.")
    gap = db.get(AdaptationCapabilityGapModel, payload["findingId"])
    if not gap or gap.project_id != project.id or gap.status != "open":
        raise ConflictError("The selected open Adapt finding was not found in this project.")

    stage = payload["stage"]
    proposal_job = None
    if stage == "apply":
        proposal_job = db.get(OperationalJobModel, payload.get("proposalJobId"))
        if not proposal_job or proposal_job.capability != REMEDIATION_PROPOSE_CAPABILITY or proposal_job.status != "succeeded" or (proposal_job.result_json or {}).get("projectId") != project.id:
            raise ConflictError("Apply requires a succeeded proposal job from this Adapt Project.")
    job_key = f"adaptation-remediation:{project.id}:{stage}:{payload['idempotencyKey']}"
    existing = db.scalar(select(OperationalJobModel).where(OperationalJobModel.job_key == job_key))
    if existing:
        return serialize_project(db, project, include_detail=True), True

    work_order_without_checksum = {
        "schemaVersion": "1.1.0", "kind": "KALP_ADAPT_REMEDIATION_WORK_ORDER",
        "businessBinding": {"tenantId": project.tenant_id, "tenantSlug": tenant.slug, "projectId": project.id},
        "sourceReportChecksum": report_checksum,
        "target": {"repository": _repository_name(project.source_repository_url), "branch": project.source_branch, "baseCommit": base_commit, "sourceChecksum": source_checksum, "dirty": False},
        "sourceFindingIds": [str((gap.resolution_json or {}).get("findingId") or gap.id)],
        "objective": payload["objective"], "allowedPaths": payload["allowedPaths"], "prohibitedPaths": payload["prohibitedPaths"],
        "prohibitedActions": ["Do not commit, push, deploy, publish, alter secrets or replace an Adapt baseline."],
        "verification": {"commands": payload["verificationCommands"], "evidenceRequirements": ["Command exit codes and bounded output", "Changed path list and candidate patch checksum", "Fresh Kalp Adapt recalibration"], "recalibrationRequired": True},
        "stopConditions": ["Stop when an unapproved path, command, credential, network target or authority change is required."],
        "execution": {"mode": stage, "provider": payload["provider"], "isolatedWorktreeRequired": True, "networkPolicy": "disabled" if payload["provider"] == "fixture" else "provider_only", "commitAllowed": False, "pushAllowed": False, "deployAllowed": False},
        "approval": {"required": True, "separateApproverRequired": True},
    }
    if proposal_job is not None:
        proposal_result = proposal_job.result_json or {}
        proposal_evidence = proposal_result.get("lastEvidence") or {}
        proposal_order = (proposal_result.get("request") or {}).get("workOrder") or {}
        proposal_checksum = str(proposal_evidence.get("proposalChecksum") or "")
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", proposal_checksum):
            raise ConflictError("The succeeded proposal job has no immutable proposal checksum.")
        work_order_without_checksum["proposalBinding"] = {
            "proposalJobId": proposal_job.id,
            "proposalWorkOrderChecksum": proposal_order.get("workOrderChecksum"),
            "proposalChecksum": proposal_checksum,
        }
    work_order = {**work_order_without_checksum, "workOrderChecksum": canonical_checksum(work_order_without_checksum, exclude_fields=())}
    capability = REMEDIATION_PROPOSE_CAPABILITY if stage == "propose" else REMEDIATION_APPLY_CAPABILITY
    job = OperationalJobModel(
        job_key=job_key, category="adaptation_remediation", capability=capability, risk_class="R2",
        status="awaiting_approval", scope_type="tenant", tenant_id=project.tenant_id,
        requested_by=str(session.user_id or "system"), correlation_id=f"adaptation:{project.id}:remediation:{stage}",
        result_json={"projectId": project.id, "tenantId": project.tenant_id, "tenantSlug": tenant.slug,
                     "repository": project.source_repository_url, "repositoryKey": _repository_name(project.source_repository_url),
                     "request": {"readOnly": stage == "propose", "repositoryKey": _repository_name(project.source_repository_url), "workOrder": work_order, "workOrderChecksum": work_order["workOrderChecksum"], "proposalJobId": payload.get("proposalJobId")},
                     "approval": {"required": True, "status": "pending"}, "executionAvailability": "awaiting_approval"},
        evidence_refs=[],
    )
    db.add(job); db.flush()
    if project.tenant_id and project.tenant_id != "platform_control":
        platform_repository.enqueue_outbox_event(
            db, tenant_id=project.tenant_id, aggregate_id=job.id,
            event_name="work.approval.requested",
            payload_json={"workItemId": job.id, "workType": "adaptation_remediation",
                          "approvalType": "adaptation_remediation", "projectId": project.id,
                          "stage": stage, "risk": job.risk_class},
        )
    db.commit()
    return serialize_project(db, project, include_detail=True), False


def approve_remediation(db: Session, *, session: SessionContext, project_id: str, job_id: str, reason: str) -> dict[str, Any]:
    project = _project_for_session(db, session, project_id)
    job = db.get(OperationalJobModel, job_id)
    if not job or job.capability not in {REMEDIATION_PROPOSE_CAPABILITY, REMEDIATION_APPLY_CAPABILITY} or (job.result_json or {}).get("projectId") != project.id:
        raise NotFoundError("Adapt remediation job not found.")
    if job.status != "awaiting_approval":
        raise ConflictError("Adapt remediation job is not awaiting approval.")
    if job.requested_by == str(session.user_id):
        raise ConflictError("Adapt remediation requires a different approver.")
    result = dict(job.result_json or {})
    result["approval"] = {"required": True, "status": "approved", "approvedBy": str(session.user_id), "approvedAt": _now(), "reason": reason}
    result["executionAvailability"] = "queued"
    job.result_json = result; job.status = "queued"
    db.add(job)
    if project.tenant_id and project.tenant_id != "platform_control":
        platform_repository.enqueue_outbox_event(
            db, tenant_id=project.tenant_id, aggregate_id=job.id,
            event_name="work.approval.decided",
            payload_json={"workItemId": job.id, "workType": "adaptation_remediation",
                          "approvalType": "adaptation_remediation", "projectId": project.id,
                          "decision": "approved", "stage": (result.get("request") or {}).get("workOrder", {}).get("execution", {}).get("mode")},
        )
    db.commit(); db.refresh(project)
    return serialize_project(db, project, include_detail=True)


def calibration_evidence_binding_error(
    job: OperationalJobModel,
    evidence: dict[str, Any],
) -> str | None:
    """Reject Adapt website artifacts that do not belong to the queued business scope."""
    request = job.result_json or {}
    if request.get("websiteContractVersion") != WEBSITE_RUNTIME_CONTRACT_VERSION:
        return None

    expected = request.get("businessBinding") or {}
    if expected != {
        "tenantId": request.get("tenantId"),
        "tenantSlug": request.get("tenantSlug"),
        "projectId": request.get("projectId"),
    } or not all(expected.values()):
        return "The calibration job does not contain a complete canonical Business Sync binding."

    expected_repository = _repository_name(str(request.get("repository") or ""))
    page_authority = evidence.get("pageDataAuthorityAudit")
    if page_authority is not None:
        if not isinstance(evidence.get("sourceDirty"), bool):
            return "Page data-authority Evidence requires an explicit source working-tree state."
        if (
            not isinstance(page_authority, dict)
            or page_authority.get("schemaVersion") != "1.0.0"
            or page_authority.get("kind") != "PAGE_DATA_AUTHORITY_AUDIT"
            or page_authority.get("artifactStatus")
            != "DISCOVERED_CANDIDATE_NOT_AUTHORITY"
            or page_authority.get("owner") != "KALP_ADAPT"
            or page_authority.get("numericScoreCalculated") is not False
            or page_authority.get("compatibilityCertified") is not False
        ):
            return "Page data-authority Evidence must use the scoreless Kalp Adapt 1.0.0 candidate contract."
        supplied_checksum = evidence.get("pageDataAuthorityAuditChecksum")
        if (
            not isinstance(supplied_checksum, str)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", supplied_checksum)
            or page_authority.get("auditChecksum") != supplied_checksum
            or canonical_checksum(
                page_authority,
                exclude_fields=("auditChecksum",),
            )
            != supplied_checksum
        ):
            return "Page data-authority Evidence checksum does not match its canonical content."
        audit_target = page_authority.get("target") or {}
        if audit_target.get("repository") != expected_repository:
            return "Page data-authority Evidence repository does not match the queued source repository."
        if (
            not isinstance(audit_target.get("sourceChecksum"), str)
            or not re.fullmatch(
                r"sha256:[a-f0-9]{64}", audit_target.get("sourceChecksum")
            )
            or audit_target.get("sourceChecksum") != evidence.get("sourceChecksum")
        ):
            return "Page data-authority Evidence source checksum does not match the analyzed source revision."
        pages = page_authority.get("pages")
        summary = page_authority.get("summary")
        if (
            not isinstance(pages, list)
            or len(pages) > 100
            or not isinstance(summary, dict)
        ):
            return "Page data-authority Evidence requires a bounded Page inventory and classification summary."
        counts = {key: 0 for key in PAGE_AUTHORITY_CLASSIFICATIONS}
        page_identities: set[tuple[str, str]] = set()
        for page in pages:
            classification = page.get("classification") if isinstance(page, dict) else None
            identity = (
                str(page.get("pageKey") or ""),
                str(page.get("route") or ""),
            ) if isinstance(page, dict) else ("", "")
            if (
                classification not in counts
                or not str(page.get("route") or "").startswith("/")
                or not page.get("pageKey")
                or not page.get("routeFile")
                or not isinstance(page.get("evidencePaths"), list)
                or not page.get("evidencePaths")
                or not all(
                    isinstance(path, str) and path
                    for path in page.get("evidencePaths")
                )
                or not str(page.get("uiLocation") or "").startswith("/")
                or not page.get("ownerCapability")
                or not page.get("detail")
                or not page.get("verify")
                or identity in page_identities
            ):
                return "Page data-authority Evidence contains an invalid Page classification record."
            page_identities.add(identity)
            counts[classification] += 1
        if summary != counts:
            return "Page data-authority Evidence summary does not match its Page records."

    plan = evidence.get("websiteCapabilityPlan")
    readiness = evidence.get("websiteRuntimeReadiness")
    runtime_evidence = evidence.get("websiteRuntimeEvidence")
    if not any(isinstance(item, dict) for item in (plan, readiness, runtime_evidence)):
        return None
    if not isinstance(plan, dict):
        return "Runtime Evidence or readiness requires its bound Website Capability Plan."
    if plan.get("schemaVersion") != WEBSITE_PLAN_CONTRACT_VERSION:
        return "Website Capability Plan must use the Authority-bound 1.4.0 contract."
    if plan.get("businessBinding") != expected:
        return "Website Capability Plan business binding does not match the queued Adapt Project."

    frontend_features = plan.get("frontendFeatures")
    if not isinstance(frontend_features, list) or len(frontend_features) > 50:
        return "Website Capability Plan requires a bounded frontend feature inventory."
    frontend_feature_keys: set[str] = set()
    for feature in frontend_features:
        if (
            not isinstance(feature, dict)
            or not isinstance(feature.get("key"), str)
            or not feature.get("key")
            or feature.get("key") in frontend_feature_keys
            or feature.get("applicability")
            not in {"REQUIRED", "SELECTABLE", "NOT_APPLICABLE"}
            or feature.get("status")
            not in {
                "OBSERVED_CANDIDATE",
                "IMPLEMENTATION_REQUIRED",
                "OWNER_SELECTION_REQUIRED",
                "NOT_APPLICABLE",
            }
            or not feature.get("selectionKey")
            or not feature.get("adminLocation")
            or not feature.get("verify")
        ):
            return "Website Capability Plan contains an invalid frontend feature record."
        frontend_feature_keys.add(feature["key"])
    if not REQUIRED_FRONTEND_FEATURE_KEYS.issubset(frontend_feature_keys):
        return "Website Capability Plan is missing required governed frontend feature decisions."

    plan_target = plan.get("target") or {}
    if plan_target.get("repository") != expected_repository:
        return "Website Capability Plan repository does not match the queued source repository."
    if not isinstance(plan_target.get("checksum"), str) or not re.fullmatch(
        r"sha256:[a-f0-9]{64}", plan_target["checksum"]
    ):
        return "Website Capability Plan requires its canonical source checksum."
    plan_checksum = evidence.get("websiteCapabilityPlanChecksum")
    if not isinstance(plan_checksum, str) or not re.fullmatch(
        r"sha256:[a-f0-9]{64}", plan_checksum
    ):
        return "Website Capability Plan requires its canonical sha256 checksum."

    for artifact, label in (
        (runtime_evidence, "Website Runtime Evidence"),
        (readiness, "Website Runtime Readiness"),
    ):
        if artifact is None:
            continue
        if (
            not isinstance(artifact, dict)
            or artifact.get("schemaVersion") != WEBSITE_RUNTIME_CONTRACT_VERSION
        ):
            return f"{label} must use the Authority-bound 1.1.0 contract."
        target = (
            (artifact.get("canonicalEvidence") or {}).get("target")
            if label == "Website Runtime Evidence"
            else artifact.get("target")
        ) or {}
        for key, value in expected.items():
            if target.get(key) != value:
                return f"{label} {key} does not match the queued Adapt Project."
        if target.get("repository") != plan_target.get("repository"):
            return f"{label} repository does not match the bound Website Capability Plan."
        if target.get("sourceChecksum") != plan_target.get("checksum"):
            return f"{label} source checksum does not match the bound Website Capability Plan."
        if artifact.get("planChecksum") != plan_checksum:
            return f"{label} plan checksum does not match the bound Website Capability Plan."
    if isinstance(runtime_evidence, dict) and isinstance(readiness, dict):
        evidence_checksum = runtime_evidence.get("canonicalEvidenceChecksum")
        if readiness.get("evidenceBundleChecksum") != evidence_checksum:
            return "Website Runtime Readiness does not reference the supplied Runtime Evidence."
    if isinstance(page_authority, dict) and (
        (page_authority.get("target") or {}).get("sourceChecksum")
        != plan_target.get("checksum")
    ):
        return "Page data-authority Evidence source checksum does not match the bound Website Capability Plan."
    return None


def record_calibration_result(
    db: Session,
    job: OperationalJobModel,
) -> None:
    """Project the governed worker result into the adaptation workspace."""
    result = job.result_json or {}
    project_id = str(result.get("projectId") or "")
    project = db.get(AdaptationProjectModel, project_id)
    if not project:
        return

    now = datetime.now(UTC)
    stages = [dict(item) for item in (project.stage_state_json or _stages())]
    if job.status == "succeeded":
        last_evidence = result.get("lastEvidence") or {}
        project.status = "calibration_evidence_received"
        project.current_stage = "repository_analysis"
        project.progress_percentage = max(project.progress_percentage, 30)
        project.last_calibrated_at = now
        completed_checks = set(
            (last_evidence.get("completedChecks") or [])
        )
        summary = dict(project.summary_json or {})
        summary.update(
            {
                "evidenceState": "candidate",
                "adapt": {
                    "status": "connected",
                    "score": last_evidence.get("score"),
                    "decision": last_evidence.get("decision"),
                    "message": last_evidence.get("nextAction")
                    or "Review the candidate analyzer evidence before proceeding.",
                    "analyzerVersion": last_evidence.get("analyzerVersion"),
                    "rulesetVersion": (last_evidence.get("ruleset") or {}).get(
                        "version"
                    ),
                    "reportChecksum": last_evidence.get(
                        "canonicalReportChecksum"
                    ),
                    "target": {
                        "repository": _repository_name(
                            project.source_repository_url
                        ),
                        "branch": last_evidence.get("sourceBranch")
                        or project.source_branch,
                        "commit": last_evidence.get("sourceRevision"),
                        "dirty": (
                            last_evidence.get("sourceDirty")
                            if isinstance(last_evidence.get("sourceDirty"), bool)
                            else None
                        ),
                    },
                },
            }
        )
        page_plan = (
            sanitize(last_evidence.get("pagePlan"))
            if isinstance(last_evidence.get("pagePlan"), dict)
            else None
        )
        if page_plan:
            summary["pagePlan"] = page_plan
        page_data_authority_audit = (
            sanitize(last_evidence.get("pageDataAuthorityAudit"))
            if isinstance(last_evidence.get("pageDataAuthorityAudit"), dict)
            else None
        )
        if page_data_authority_audit:
            summary["pageDataAuthorityAudit"] = page_data_authority_audit
        website_capability_plan = (
            sanitize(last_evidence.get("websiteCapabilityPlan"))
            if isinstance(last_evidence.get("websiteCapabilityPlan"), dict)
            else None
        )
        if website_capability_plan:
            summary["websiteCapabilityPlan"] = website_capability_plan
        website_runtime_readiness = (
            sanitize(last_evidence.get("websiteRuntimeReadiness"))
            if isinstance(last_evidence.get("websiteRuntimeReadiness"), dict)
            else None
        )
        if website_runtime_readiness:
            summary["websiteRuntimeReadiness"] = website_runtime_readiness
        project.summary_json = summary
        for stage in stages:
            if stage.get("key") == "source_snapshot":
                stage.update(
                    {
                        "status": "complete",
                        "detail": "An authorized worker reported immutable source evidence.",
                    }
                )
            if (
                stage.get("key") == "repository_analysis"
                and "repository" in completed_checks
            ):
                stage.update(
                    {
                        "status": "complete",
                        "detail": "Repository analysis evidence was reported by Operations.",
                    }
                )
        gap = db.scalar(
            select(AdaptationCapabilityGapModel).where(
                AdaptationCapabilityGapModel.project_id == project.id,
                AdaptationCapabilityGapModel.code
                == "operations.adapt_worker_unavailable",
            )
        )
        if gap:
            gap.status = "resolved"
            gap.evidence_refs = list(job.evidence_refs or [])
            gap.resolution_json = {
                "jobId": job.id,
                "resolvedAt": now.isoformat(),
            }
        if "findings" in last_evidence:
            _reconcile_analyzer_findings(
                db,
                project=project,
                job=job,
                findings=(
                    last_evidence.get("findings")
                    if isinstance(last_evidence.get("findings"), list)
                    else []
                ),
                observed_at=now,
                report_checksum=str(
                    last_evidence.get("canonicalReportChecksum") or ""
                )
                or None,
                source_revision=str(last_evidence.get("sourceRevision") or "")
                or None,
            )
        first_ref = next(iter(job.evidence_refs or []), None)
        db.add(
            AdaptationArtifactModel(
                project_id=project.id,
                artifact_type="calibration_evidence",
                status="candidate",
                checksum=first_ref if str(first_ref or "").startswith("sha256:") else None,
                source_revision=(
                    (result.get("lastEvidence") or {}).get("sourceRevision")
                ),
                evidence_ref=first_ref,
                metadata_json={
                    "jobId": job.id,
                    "completedChecks": sorted(completed_checks),
                },
                created_by=str(result.get("workerId") or "operations-worker"),
            )
        )
        if page_plan:
            db.add(
                AdaptationArtifactModel(
                    project_id=project.id,
                    artifact_type="single_page_plan",
                    status="candidate",
                    checksum=(
                        last_evidence.get("pagePlanChecksum")
                        if str(last_evidence.get("pagePlanChecksum") or "").startswith(
                            "sha256:"
                        )
                        else None
                    ),
                    source_revision=(
                        (result.get("lastEvidence") or {}).get("sourceRevision")
                    ),
                    evidence_ref=(
                        last_evidence.get("pagePlanChecksum")
                        if str(last_evidence.get("pagePlanChecksum") or "").startswith(
                            "sha256:"
                        )
                        else None
                    ),
                    metadata_json={
                        "jobId": job.id,
                        "artifactStatus": page_plan.get("artifactStatus"),
                        "page": page_plan.get("page"),
                        "sectionCount": len(page_plan.get("sections") or []),
                    },
                    created_by=str(result.get("workerId") or "operations-worker"),
                )
            )
        if page_data_authority_audit:
            page_authority_checksum = last_evidence.get(
                "pageDataAuthorityAuditChecksum"
            )
            db.add(
                AdaptationArtifactModel(
                    project_id=project.id,
                    artifact_type="page_data_authority_audit",
                    status="candidate",
                    checksum=page_authority_checksum,
                    source_revision=(
                        (result.get("lastEvidence") or {}).get("sourceRevision")
                    ),
                    evidence_ref=page_authority_checksum,
                    metadata_json={
                        "jobId": job.id,
                        "artifactStatus": page_data_authority_audit.get(
                            "artifactStatus"
                        ),
                        "pageCount": len(
                            page_data_authority_audit.get("pages") or []
                        ),
                        "summary": page_data_authority_audit.get("summary") or {},
                        "numericScoreCalculated": False,
                        "compatibilityCertified": False,
                    },
                    created_by=str(
                        result.get("workerId") or "operations-worker"
                    ),
                )
            )
        if website_capability_plan:
            db.add(
                AdaptationArtifactModel(
                    project_id=project.id,
                    artifact_type="website_capability_plan",
                    status="candidate",
                    checksum=(
                        last_evidence.get("websiteCapabilityPlanChecksum")
                        if str(last_evidence.get("websiteCapabilityPlanChecksum") or "").startswith(
                            "sha256:"
                        )
                        else None
                    ),
                    source_revision=(
                        (result.get("lastEvidence") or {}).get("sourceRevision")
                    ),
                    evidence_ref=(
                        last_evidence.get("websiteCapabilityPlanChecksum")
                        if str(last_evidence.get("websiteCapabilityPlanChecksum") or "").startswith(
                            "sha256:"
                        )
                        else None
                    ),
                    metadata_json={
                        "jobId": job.id,
                        "artifactStatus": website_capability_plan.get("artifactStatus"),
                        "owner": website_capability_plan.get("owner"),
                        "mutationPolicy": website_capability_plan.get("mutationPolicy"),
                        "capabilityCount": len(website_capability_plan.get("capabilities") or []),
                    },
                    created_by=str(result.get("workerId") or "operations-worker"),
                )
            )
        if website_runtime_readiness:
            db.add(
                AdaptationArtifactModel(
                    project_id=project.id,
                    artifact_type="website_runtime_readiness",
                    status="candidate",
                    checksum=(
                        last_evidence.get("websiteRuntimeReadinessChecksum")
                        if str(last_evidence.get("websiteRuntimeReadinessChecksum") or "").startswith(
                            "sha256:"
                        )
                        else None
                    ),
                    source_revision=(
                        (result.get("lastEvidence") or {}).get("sourceRevision")
                    ),
                    evidence_ref=(
                        last_evidence.get("websiteRuntimeReadinessChecksum")
                        if str(last_evidence.get("websiteRuntimeReadinessChecksum") or "").startswith(
                            "sha256:"
                        )
                        else None
                    ),
                    metadata_json={
                        "jobId": job.id,
                        "kind": website_runtime_readiness.get("kind"),
                        "assessmentStatus": website_runtime_readiness.get("assessmentStatus"),
                        "numericScoreCalculated": website_runtime_readiness.get("numericScoreCalculated"),
                        "compatibilityCertified": website_runtime_readiness.get("compatibilityCertified"),
                    },
                    created_by=str(result.get("workerId") or "operations-worker"),
                )
            )
    elif job.status == "failed":
        project.status = "calibration_failed"
        project.current_stage = "source_snapshot"
        for stage in stages:
            if stage.get("key") == "source_snapshot":
                stage.update(
                    {
                        "status": "attention",
                        "detail": "The latest worker run failed. Inspect operational evidence before retrying.",
                    }
                )

    project.stage_state_json = stages
    project.version += 1
    db.add(project)
    db.commit()


def _serialize_task(task: AdaptationTaskModel) -> dict[str, Any]:
    return {
        "id": task.id,
        "projectId": task.project_id,
        "findingId": task.gap_id,
        "dedupeKey": task.dedupe_key,
        "taskType": task.task_type,
        "title": task.title,
        "businessSummary": task.business_summary,
        "developerDetail": task.developer_detail,
        "priority": task.priority,
        "status": task.status,
        "pageKey": task.page_key,
        "route": task.route,
        "assignedTo": task.assigned_to,
        "sourceReportChecksum": task.source_report_checksum,
        "sourceRevision": task.source_revision,
        "scope": sanitize(task.scope_json or {}),
        "evidence": sanitize(task.evidence_json or {}),
        "activity": sanitize(task.activity_json or []),
        "version": task.version,
        "completedAt": task.completed_at.isoformat() if task.completed_at else None,
        "updatedAt": task.updated_at.isoformat(),
    }


def _task_set_for_project(db: Session, project: AdaptationProjectModel) -> dict[str, Any]:
    tasks = list(
        db.scalars(
            select(AdaptationTaskModel)
            .where(AdaptationTaskModel.project_id == project.id)
            .order_by(
                AdaptationTaskModel.completed_at.is_(None).desc(),
                AdaptationTaskModel.updated_at.desc(),
            )
        )
    )
    counts: dict[str, int] = {}
    for task in tasks:
        counts[task.status] = counts.get(task.status, 0) + 1
    open_count = sum(
        count for state, count in counts.items() if state not in {"completed", "superseded"}
    )
    latest_activity = sorted(
        [item for task in tasks for item in (task.activity_json or [])],
        key=lambda item: str(item.get("at") or ""),
        reverse=True,
    )[:10]
    return {
        "schemaVersion": "kalp-adapt-task-set/v1",
        "projectId": project.id,
        "tenantId": project.tenant_id,
        "sourceReportChecksum": (
            ((project.summary_json or {}).get("adapt") or {}).get("reportChecksum")
        ),
        "counts": counts,
        "businessDigest": {
            "cadence": (
                ((project.summary_json or {}).get("ownerInputs") or {}).get(
                    "notificationCadence", "source_revision"
                )
            ),
            "headline": (
                f"{open_count} Adapt task{'s' if open_count != 1 else ''} need attention."
                if open_count
                else "No open Adapt tasks need attention."
            ),
            "recentActivity": sanitize(latest_activity),
        },
        "items": [_serialize_task(task) for task in tasks],
    }


def list_adaptation_tasks(
    db: Session, *, session: SessionContext, project_id: str
) -> dict[str, Any]:
    project = _project_for_session(db, session, project_id)
    return _task_set_for_project(db, project)


def transition_adaptation_task(
    db: Session,
    *,
    session: SessionContext,
    project_id: str,
    task_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    project = _project_for_session(db, session, project_id)
    task = db.get(AdaptationTaskModel, task_id)
    if task is None or task.project_id != project.id:
        raise NotFoundError("Adapt task not found.")
    if task.version != payload["expectedVersion"]:
        raise ConflictError("Adapt task changed; refresh before updating it.")
    action = payload["action"]
    transitions = {
        "triage": ({"detected", "blocked"}, "ready"),
        "claim": ({"ready", "blocked"}, "assigned"),
        "start": ({"assigned", "ready"}, "in_progress"),
        "block": ({"ready", "assigned", "in_progress", "verifying"}, "blocked"),
        "submit": ({"in_progress"}, "verifying"),
        "reopen": ({"blocked", "verifying", "completed"}, "ready"),
    }
    allowed_from, next_status = transitions[action]
    if task.status not in allowed_from:
        raise ConflictError(
            f"Task action {action} is unavailable while status is {task.status}."
        )
    evidence_refs = payload.get("evidenceRefs") or []
    if action == "submit" and not evidence_refs:
        raise ConflictError("Submitting work for verification requires evidence references.")
    actor = str(session.user_id or session.email or "system")
    if action == "claim" and project.tenant_id and project.tenant_id != "platform_control":
        task.assigned_to = str(payload.get("assignee") or actor)
    if action == "reopen":
        task.completed_at = None
    task.status = next_status
    task.evidence_json = {
        **(task.evidence_json or {}),
        "submissionEvidenceRefs": evidence_refs,
    }
    task.activity_json = [
        *(task.activity_json or []),
        {
            "at": _now(),
            "type": f"task_{action}",
            "actor": actor,
            "message": payload["note"],
            "evidenceRefs": evidence_refs,
        },
    ][-100:]
    task.version += 1
    db.add(task)
    if action == "claim":
        platform_repository.enqueue_outbox_event(
            db, tenant_id=project.tenant_id, aggregate_id=task.id,
            event_name="work.item.assigned",
            payload_json={"workItemId": task.id, "workType": "adaptation_task",
                          "projectId": project.id, "assigneeUserId": task.assigned_to,
                          "priority": task.priority},
        )
    db.commit()
    db.refresh(task)
    return _serialize_task(task)


def get_adapt_task_agent_context(
    db: Session, *, session: SessionContext, project_id: str, task_id: str
) -> dict[str, Any]:
    project = _project_for_session(db, session, project_id)
    task = db.get(AdaptationTaskModel, task_id)
    if task is None or task.project_id != project.id:
        raise NotFoundError("Adapt task not found.")
    finding_id = str((task.evidence_json or {}).get("findingId") or "")
    candidate_jobs = list(
        db.scalars(
            select(OperationalJobModel)
            .where(
                OperationalJobModel.tenant_id == project.tenant_id,
                OperationalJobModel.capability.in_(
                    [REMEDIATION_PROPOSE_CAPABILITY, REMEDIATION_APPLY_CAPABILITY]
                ),
            )
            .order_by(OperationalJobModel.created_at.desc())
            .limit(50)
        )
    )
    approved_work_order = None
    for job in candidate_jobs:
        result = job.result_json or {}
        order = (result.get("request") or {}).get("workOrder") or {}
        if (
            _job_belongs_to_project(job, project)
            and (result.get("approval") or {}).get("status") == "approved"
            and finding_id in (order.get("sourceFindingIds") or [])
        ):
            approved_work_order = {
                "jobId": job.id,
                "jobStatus": job.status,
                "workOrder": sanitize(order),
            }
            break
    tenant = db.get(TenantModel, project.tenant_id)
    return {
        "schemaVersion": "kalp-adapt-agent-context/v1",
        "authority": {
            "taskOwner": "BUSINESS_CORE",
            "findingAndScoreOwner": "KALP_ADAPT",
            "executionOwner": "KALP_OPERATIONS_OR_APPROVED_AGENT",
        },
        "businessBinding": {
            "tenantId": project.tenant_id,
            "tenantSlug": tenant.slug if tenant else None,
            "projectId": project.id,
            "taskId": task.id,
        },
        "repository": {
            "url": project.source_repository_url,
            "branch": project.source_branch,
            "sourceRevision": task.source_revision,
        },
        "task": _serialize_task(task),
        "approvedWorkOrder": approved_work_order,
        "commands": {
            "context": "kalp-adapt bridge-context . --json",
            "scopeCheck": "kalp-adapt bridge-check . --json",
            "verification": "kalp-adapt bridge-verify . --json",
        },
    }


def serialize_project(
    db: Session, project: AdaptationProjectModel, *, include_detail: bool
) -> dict[str, Any]:
    tenant = db.get(TenantModel, project.tenant_id)
    task_set = _task_set_for_project(db, project)
    report_jobs = list(
        db.scalars(
        select(OperationalJobModel)
        .where(
            OperationalJobModel.tenant_id == project.tenant_id,
            OperationalJobModel.capability == ADAPT_REPORT_CAPABILITY,
            OperationalJobModel.status == "succeeded",
        )
        .order_by(OperationalJobModel.created_at.desc())
        .limit(25)
        )
    )
    latest_report = next(
        (item for item in report_jobs if _job_belongs_to_project(item, project)),
        None,
    )
    report = (
        sanitize((latest_report.result_json or {}).get("report") or {})
        if latest_report
        else None
    )
    if not report:
        report = sanitize((project.summary_json or {}).get("adapt") or {}) or None
    diagnosis_jobs = list(
        db.scalars(
            select(OperationalJobModel)
            .where(
                OperationalJobModel.tenant_id == project.tenant_id,
                OperationalJobModel.capability == ADAPT_DIAGNOSIS_CAPABILITY,
                OperationalJobModel.status == "succeeded",
            )
            .order_by(OperationalJobModel.created_at.desc())
            .limit(25)
        )
    )
    technical_diagnosis = next(
        (
            sanitize((item.result_json or {}).get("diagnosis") or {})
            for item in diagnosis_jobs
            if _job_belongs_to_project(item, project)
            and (
                not report
                or ((item.result_json or {}).get("diagnosis") or {}).get(
                    "sourceReportChecksum"
                )
                == report.get("reportChecksum")
            )
        ),
        None,
    )
    page_data_authority_audit = sanitize(
        (project.summary_json or {}).get("pageDataAuthorityAudit") or {}
    ) or None
    page_data_authority_summary = (
        {
            "schemaVersion": page_data_authority_audit.get("schemaVersion"),
            "kind": page_data_authority_audit.get("kind"),
            "artifactStatus": page_data_authority_audit.get("artifactStatus"),
            "owner": page_data_authority_audit.get("owner"),
            "target": page_data_authority_audit.get("target") or {},
            "summary": page_data_authority_audit.get("summary") or {},
            "pageCount": len(page_data_authority_audit.get("pages") or []),
            "numericScoreCalculated": False,
            "compatibilityCertified": False,
            "auditChecksum": page_data_authority_audit.get("auditChecksum"),
        }
        if page_data_authority_audit
        else None
    )
    stages = [dict(item) for item in (project.stage_state_json or [])]
    progress_percentage = project.progress_percentage
    current_stage = project.current_stage
    if report:
        progress_percentage = max(progress_percentage, 30)
        current_stage = (
            current_stage
            if current_stage not in {"intake", "source_snapshot"}
            else "repository_analysis"
        )
        for stage in stages:
            if stage.get("key") in {"source_snapshot", "repository_analysis"}:
                stage.update(
                    {
                        "status": "complete",
                        "detail": "Governed Kalp Adapt evidence is attached for this repository.",
                    }
                )

    remediation_jobs = list(
        db.scalars(
            select(OperationalJobModel)
            .where(
                OperationalJobModel.tenant_id == project.tenant_id,
                OperationalJobModel.capability.in_(
                    [REMEDIATION_PROPOSE_CAPABILITY, REMEDIATION_APPLY_CAPABILITY]
                ),
            )
            .order_by(OperationalJobModel.created_at.desc())
            .limit(25)
        )
    )
    project_remediation_jobs = [
        item for item in remediation_jobs if _job_belongs_to_project(item, project)
    ]
    latest_work_order_job = next(
        (
            item
            for item in project_remediation_jobs
            if ((item.result_json or {}).get("request") or {}).get("workOrder")
        ),
        None,
    )
    latest_apply_job = next(
        (
            item
            for item in project_remediation_jobs
            if item.capability == REMEDIATION_APPLY_CAPABILITY
        ),
        None,
    )
    target = (report or {}).get("target") or {}
    immutable_revision_ready = bool(
        target.get("commit") and target.get("dirty") is False
    )
    report_ready = bool((report or {}).get("reportChecksum"))
    runtime_readiness = sanitize(
        (project.summary_json or {}).get("websiteRuntimeReadiness") or {}
    )
    evidence_ready = bool(
        runtime_readiness.get("assessmentStatus") == "EVIDENCE_COMPLETE"
    )
    work_order_ready = latest_work_order_job is not None
    binding_ready = bool(tenant and tenant.slug)
    if evidence_ready:
        bridge_state = "EVIDENCE_READY"
        bridge_next_action = (
            "Review immutable evidence and accept or reject the adaptation outcome."
        )
    elif latest_apply_job:
        bridge_state = "VERIFYING"
        bridge_next_action = (
            "Complete verification and run a fresh Kalp Adapt calibration."
        )
    elif work_order_ready:
        bridge_state = "WORK_ORDER_READY"
        bridge_next_action = (
            "Approve the bounded work order before an agent changes source."
        )
    elif binding_ready and report_ready and immutable_revision_ready:
        bridge_state = "CONTEXT_READY"
        bridge_next_action = (
            "Create a checksum-bound remediation work order from the current findings."
        )
    else:
        bridge_state = "READY_TO_INSTALL"
        bridge_next_action = (
            "Install the Bridge, bind this project, and capture a clean deterministic report."
        )

    tenant_slug = tenant.slug if tenant else "<tenant-slug>"
    agent_bridge = {
        "contractVersion": "kalp-adapt-bridge/v0.2",
        "state": bridge_state,
        "authority": "KALP_ADAPT",
        "canonicalContract": ".kalp/bridge/manifest.json",
        "sourceBinding": {
            "repository": project.source_repository_url,
            "branch": project.source_branch,
            "tenantId": project.tenant_id,
            "tenantSlug": tenant.slug if tenant else None,
            "projectId": project.id,
            "complete": binding_ready,
        },
        "requirements": [
            {"key": "business_binding", "label": "Business binding", "ready": binding_ready, "detail": "Tenant and Adapt project identity are canonical."},
            {"key": "read_only_consent", "label": "Read-only source consent", "ready": bool(project.consent_read_only), "detail": "Inspection remains non-mutating until a work order is approved."},
            {"key": "deterministic_report", "label": "Deterministic report", "ready": report_ready, "detail": "Kalp Adapt owns the report checksum and findings."},
            {"key": "immutable_revision", "label": "Immutable source revision", "ready": immutable_revision_ready, "detail": "A clean commit anchors agent context and later evidence."},
            {"key": "bounded_work_order", "label": "Bounded work order", "ready": work_order_ready, "detail": "Allowed paths and verification commands constrain source mutation."},
            {"key": "verified_evidence", "label": "Verified evidence", "ready": evidence_ready, "detail": "Fresh verification remains separate from agent implementation."},
        ],
        "providers": [
            {"id": "codex", "label": "Codex", "support": "READY", "projection": "AGENTS.md"},
            {"id": "claude", "label": "Claude Code", "support": "READY", "projection": "CLAUDE.md"},
            {"id": "gemini", "label": "Gemini", "support": "READY", "projection": "GEMINI.md"},
            {"id": "antigravity", "label": "Antigravity", "support": "READY", "projection": ".agents/rules/kalp-adapt.md"},
            {"id": "freebuff", "label": "Freebuff", "support": "BASIC", "projection": ".freebuff/KALP_ADAPT.md"},
        ],
        "installCommand": (
            f"kalp-adapt bridge-install . --project-id {project.id} "
            f"--tenant-id {project.tenant_id} --tenant-slug {tenant_slug} "
            "--providers codex,claude,gemini,antigravity,freebuff"
        ),
        "nextAction": bridge_next_action,
    }
    result: dict[str, Any] = {
        "id": project.id,
        "tenant": {
            "id": project.tenant_id,
            "slug": tenant.slug if tenant else None,
            "displayName": tenant.display_name if tenant else project.business_name,
        },
        "adaptBinding": {
            "tenantId": project.tenant_id,
            "tenantSlug": tenant.slug if tenant else None,
            "projectId": project.id,
            "authority": "BUSINESS_SYNC",
            "complete": bool(tenant and tenant.slug),
        },
        "agentBridge": agent_bridge,
        "adaptTaskSet": task_set if include_detail else {
            "schemaVersion": task_set["schemaVersion"],
            "projectId": task_set["projectId"],
            "sourceReportChecksum": task_set["sourceReportChecksum"],
            "counts": task_set["counts"],
            "businessDigest": task_set["businessDigest"],
            "items": [],
        },
        "businessName": project.business_name,
        "status": project.status,
        "currentStage": current_stage,
        "progressPercentage": progress_percentage,
        "source": {
            "repositoryUrl": project.source_repository_url,
            "branch": project.source_branch,
            "websiteUrl": project.source_website_url,
            "dataSourceMode": project.data_source_mode,
            "readOnly": project.consent_read_only,
        },
        "calibrationPolicy": sanitize(project.calibration_policy_json or {}),
        "lastCalibratedAt": (
            project.last_calibrated_at.isoformat()
            if project.last_calibrated_at
            else None
        ),
        "nextCalibrationAt": (
            project.next_calibration_at.isoformat()
            if project.next_calibration_at
            else None
        ),
        "adapt": report
        or {
            "status": "not_connected",
            "score": None,
            "decision": None,
            "message": "No governed Kalp Adapt report is attached.",
        },
        "evidenceState": (project.summary_json or {}).get("evidenceState", "candidate"),
        "ownerInputs": sanitize((project.summary_json or {}).get("ownerInputs") or {}),
        "intelligenceProposal": sanitize(
            (project.summary_json or {}).get("latestIntelligenceProposal") or {}
        ),
        "pagePlan": sanitize((project.summary_json or {}).get("pagePlan") or {})
        or None,
        "pageDataAuthorityAudit": page_data_authority_audit if include_detail else None,
        "pageDataAuthorityAuditSummary": page_data_authority_summary,
        "websiteCapabilityPlan": sanitize(
            (project.summary_json or {}).get("websiteCapabilityPlan") or {}
        )
        or None,
        "websiteRuntimeReadiness": sanitize(
            (project.summary_json or {}).get("websiteRuntimeReadiness") or {}
        )
        or None,
        "technicalDiagnosis": technical_diagnosis,
        "version": project.version,
        "updatedAt": project.updated_at.isoformat(),
    }
    if include_detail:
        gaps = list(
            db.scalars(
                select(AdaptationCapabilityGapModel)
                .where(AdaptationCapabilityGapModel.project_id == project.id)
                .order_by(AdaptationCapabilityGapModel.created_at.desc())
            )
        )
        artifacts = list(
            db.scalars(
                select(AdaptationArtifactModel)
                .where(AdaptationArtifactModel.project_id == project.id)
                .order_by(AdaptationArtifactModel.created_at.desc())
            )
        )
        candidate_jobs = list(
            db.scalars(
                select(OperationalJobModel)
                .where(
                    OperationalJobModel.tenant_id == project.tenant_id,
                    OperationalJobModel.capability.in_(
                        [
                            CALIBRATION_CAPABILITY,
                            ADAPT_REPORT_CAPABILITY,
                            ADAPT_DIAGNOSIS_CAPABILITY,
                            REMEDIATION_PROPOSE_CAPABILITY,
                            REMEDIATION_APPLY_CAPABILITY,
                        ]
                    ),
                )
                .order_by(OperationalJobModel.created_at.desc())
                .limit(50)
            )
        )
        jobs = [
            item
            for item in candidate_jobs
            if _job_belongs_to_project(item, project)
        ][:25]
        evidence_runs = []
        for item in jobs:
            if item.capability != ADAPT_REPORT_CAPABILITY:
                continue
            job_result = item.result_json or {}
            imported_report = job_result.get("report") or {}
            import_state = job_result.get("evidenceImport") or {}
            evidence_runs.append({
                "id": item.id,
                "status": import_state.get("state") or "registered",
                "sourceLabel": import_state.get("sourceLabel"),
                "reportChecksum": imported_report.get("reportChecksum"),
                "sourceRevision": (imported_report.get("target") or {}).get("commit"),
                "sourceChecksum": (imported_report.get("target") or {}).get("checksum"),
                "score": imported_report.get("score"),
                "decision": imported_report.get("decision"),
                "reconciled": bool(import_state.get("reconcileFindings")),
                "createdAt": item.created_at.isoformat(),
            })
        comparison_ready = len(evidence_runs) >= 2
        result.update(
            {
                "stages": sanitize(stages),
                "gaps": [
                    {
                        "id": item.id,
                        "code": item.code,
                        "category": item.category,
                        "severity": item.severity,
                        "title": item.title,
                        "detail": item.detail,
                        "ownerWorkstream": item.owner_workstream,
                        "status": item.status,
                        "evidenceRefs": sanitize(item.evidence_refs or []),
                        "ruleId": (item.resolution_json or {}).get("ruleId"),
                        "claim": (item.resolution_json or {}).get("claim"),
                        "classification": (item.resolution_json or {}).get(
                            "auditClassification"
                        ),
                        "evaluationState": (item.resolution_json or {}).get(
                            "evaluationState"
                        ),
                        "releaseBlocking": bool(
                            (item.resolution_json or {}).get("releaseBlocking")
                        ),
                        "hardGate": bool(
                            (item.resolution_json or {}).get("hardGate")
                        ),
                        "affectedPaths": sanitize(
                            (item.resolution_json or {}).get("affectedPaths")
                            or []
                        ),
                        "remediationKey": (item.resolution_json or {}).get(
                            "remediationKey"
                        ),
                        "earnedPoints": (item.resolution_json or {}).get(
                            "earnedPoints"
                        ),
                        "possiblePoints": (item.resolution_json or {}).get(
                            "possiblePoints"
                        ),
                        "progress": sanitize(
                            (item.resolution_json or {}).get("progress") or {}
                        ),
                    }
                    for item in gaps
                ],
                "artifacts": [
                    {
                        "id": item.id,
                        "type": item.artifact_type,
                        "status": item.status,
                        "checksum": item.checksum,
                        "sourceRevision": item.source_revision,
                        "evidenceRef": item.evidence_ref,
                    }
                    for item in artifacts
                ],
                "jobs": [
                    {
                        "id": item.id,
                        "capability": item.capability,
                        "status": item.status,
                        "riskClass": item.risk_class,
                        "correlationId": item.correlation_id,
                        "createdAt": item.created_at.isoformat(),
                        "evidenceRefs": sanitize(item.evidence_refs or []),
                        "executionAvailability": (
                            item.result_json or {}
                        ).get("executionAvailability"),
                        "tenantSlug": (item.result_json or {}).get("tenantSlug"),
                        "targetUrl": (item.result_json or {}).get("targetUrl"),
                        "checks": sanitize((item.result_json or {}).get("checks") or []),
                        "remediation": sanitize({
                            "workOrder": ((item.result_json or {}).get("request") or {}).get("workOrder"),
                            "approval": (item.result_json or {}).get("approval"),
                            "lastEvidence": (item.result_json or {}).get("lastEvidence"),
                            "proposalJobId": ((item.result_json or {}).get("request") or {}).get("proposalJobId"),
                        }) if item.capability in {REMEDIATION_PROPOSE_CAPABILITY, REMEDIATION_APPLY_CAPABILITY} else None,
                    }
                    for item in jobs
                ],
                "evidenceRuns": evidence_runs,
                "evidenceComparison": {
                    "ready": comparison_ready,
                    "reason": (
                        "Two or more immutable reports are available for comparison."
                        if comparison_ready
                        else "Import a later immutable rerun before comparing evidence."
                    ),
                    "latestReportChecksum": (
                        evidence_runs[0]["reportChecksum"] if evidence_runs else None
                    ),
                    "previousReportChecksum": (
                        evidence_runs[1]["reportChecksum"]
                        if comparison_ready
                        else None
                    ),
                },
                "calibrationInbox": [
                    {
                        "id": item.id,
                        "title": item.title,
                        "status": "done" if item.status == "resolved" else "open",
                        "owner": item.owner_workstream,
                        "reason": item.detail,
                        "priority": (
                            "blocker"
                            if bool((item.resolution_json or {}).get("hardGate"))
                            else item.severity
                        ),
                        "source": (
                            "kalp-adapt"
                            if item.code.startswith(ANALYZER_GAP_PREFIX)
                            else "platform"
                        ),
                        "ruleId": (item.resolution_json or {}).get("ruleId"),
                    }
                    for item in gaps
                ],
            }
        )
    return result
