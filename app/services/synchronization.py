"""Governed, read-only synchronization inspection for one business."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import OperationalJobModel
from app.repositories import platform as platform_repository
from app.services.business_data_audit import audit_business_data
from app.services.errors import ConflictError, NotFoundError
from app.services.operations import sanitize


CONTRACT_VERSION = "1.0.0"
CAPABILITY = "business.synchronization.inspect"
ADAPT_REPORT_CAPABILITY = "business.synchronization.adapt_report.ingest"
ADAPT_DIAGNOSIS_CAPABILITY = "business.synchronization.adapt_diagnosis.ingest"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _stage(key: str, label: str, percentage: int, status: str, detail: str) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "percentage": percentage,
        "status": status,
        "detail": detail,
        "observedAt": _now(),
    }


def _adapt_projection(
    db: Session,
    *,
    tenant_id: str,
    deployment: Any,
) -> dict[str, Any]:
    report_job = db.scalar(
        select(OperationalJobModel)
        .where(
            OperationalJobModel.tenant_id == tenant_id,
            OperationalJobModel.capability == ADAPT_REPORT_CAPABILITY,
            OperationalJobModel.status == "succeeded",
        )
        .order_by(OperationalJobModel.created_at.desc())
        .limit(1)
    )
    raw = ((report_job.result_json or {}).get("report") or {}) if report_job else {}
    if not raw and deployment:
        metadata = deployment.metadata_json or {}
        raw = metadata.get("adaptReport") or metadata.get("adapt") or {}
    score = raw.get("score")
    if not isinstance(score, (int, float)) or not 0 <= score <= 100:
        return {
            "status": "not_connected",
            "score": None,
            "analyzerVersion": None,
            "rulesetVersion": None,
            "decision": None,
            "blockingFindings": [],
            "message": "No governed Kalp Adapt report is registered for this business.",
        }
    return {
        "status": "connected",
        "score": round(float(score), 1),
        "analyzerVersion": str(raw.get("analyzerVersion") or "unknown"),
        "rulesetVersion": str(raw.get("rulesetVersion") or "unknown"),
        "decision": str(raw.get("decision") or "unknown"),
        "blockingFindings": sanitize(raw.get("blockingFindings") or []),
        "reportChecksum": raw.get("reportChecksum"),
        "target": sanitize(raw.get("target") or {}),
        "message": "Compatibility score is supplied by Kalp Adapt; Business Core does not recalculate it.",
    }


def _connection_projection(tenant: Any, deployment: Any, adapt: dict[str, Any]) -> list[dict[str, Any]]:
    repository_configured = bool(
        deployment and (deployment.repo_id or deployment.repo_url or deployment.repo_name)
    )
    return [
        {
            "key": "repository",
            "label": "Repository",
            "status": "configured" if repository_configured else "not_configured",
            "readiness": 50 if repository_configured else 0,
            "detail": (
                "Repository registration found; provider authorization still requires a verified observation."
                if repository_configured
                else "No repository is registered for this business."
            ),
        },
        {
            "key": "database",
            "label": "Business database",
            "status": "connected",
            "readiness": 100,
            "detail": "Tenant-scoped runtime data was read successfully.",
        },
        {
            "key": "business_api",
            "label": "Business API",
            "status": "connected",
            "readiness": 100,
            "detail": "Authenticated tenant-scoped inspection completed.",
        },
        {
            "key": "kalp_adapt",
            "label": "Kalp Adapt",
            "status": adapt["status"],
            "readiness": 100 if adapt["status"] == "connected" else 0,
            "detail": adapt["message"],
        },
    ]


def _serialize_job(row: OperationalJobModel) -> dict[str, Any]:
    result = sanitize(row.result_json or {})
    return {
        "contractVersion": CONTRACT_VERSION,
        "jobId": row.id,
        "status": row.status,
        "tenantId": row.tenant_id,
        "progressPercentage": result.get("progressPercentage", 0),
        "connectionReadinessPercentage": result.get("connectionReadinessPercentage", 0),
        "stages": result.get("stages", []),
        "connections": result.get("connections", []),
        "adapt": result.get("adapt", {}),
        "issues": result.get("issues", []),
        "requiresAction": result.get("requiresAction", False),
        "readOnly": True,
        "createdAt": row.created_at.isoformat(),
        "updatedAt": row.updated_at.isoformat(),
    }


def get_synchronization(db: Session, *, tenant_slug_or_id: str) -> dict[str, Any]:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug_or_id)
    if tenant is None:
        tenant = platform_repository.get_tenant_by_id(db, tenant_slug_or_id)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_slug_or_id}' was not found.")
    latest = db.scalar(
        select(OperationalJobModel)
        .where(
            OperationalJobModel.tenant_id == str(tenant.id),
            OperationalJobModel.capability == CAPABILITY,
        )
        .order_by(OperationalJobModel.created_at.desc())
        .limit(1)
    )
    return {
        "contractVersion": CONTRACT_VERSION,
        "tenant": {
            "id": str(tenant.id),
            "slug": tenant.slug,
            "displayName": tenant.display_name,
        },
        "latestJob": _serialize_job(latest) if latest else None,
        "readOnly": True,
    }


def run_synchronization(
    db: Session,
    settings: Settings,
    *,
    tenant_slug_or_id: str,
    actor_user_id: str,
    idempotency_key: str,
    mode: str,
) -> tuple[dict[str, Any], bool]:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug_or_id)
    if tenant is None:
        tenant = platform_repository.get_tenant_by_id(db, tenant_slug_or_id)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_slug_or_id}' was not found.")

    intent = {"tenantId": str(tenant.id), "mode": mode}
    intent_checksum = hashlib.sha256(
        json.dumps(intent, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    job_key = f"sync:{tenant.id}:{idempotency_key}"
    existing = db.scalar(select(OperationalJobModel).where(OperationalJobModel.job_key == job_key))
    if existing:
        existing_checksum = ((existing.result_json or {}).get("request") or {}).get("checksum")
        if existing_checksum != intent_checksum:
            raise ConflictError("The idempotency key was already used with different synchronization intent.")
        return _serialize_job(existing), True

    job = OperationalJobModel(
        job_key=job_key,
        category="business_synchronization",
        capability=CAPABILITY,
        risk_class="R0",
        status="running",
        scope_type="tenant",
        tenant_id=str(tenant.id),
        requested_by=actor_user_id,
        result_json={
            "request": {"mode": mode, "checksum": intent_checksum},
            "progressPercentage": 5,
            "stages": [_stage("accepted", "Request accepted", 5, "complete", "Read-only inspection accepted.")],
        },
        correlation_id=f"sync:{tenant.id}:{idempotency_key}",
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    stages = list((job.result_json or {}).get("stages") or [])
    try:
        stages.append(_stage("authorization", "Authorization verified", 15, "complete", "Platform tenant-management permission verified."))
        deployment = platform_repository.get_tenant_website_deployment(db, tenant_id=str(tenant.id))
        stages.append(_stage("repository", "Repository registration inspected", 30, "complete", "Repository metadata inspected without cloning or modifying code."))
        audit = audit_business_data(db, settings, tenant_slug=tenant.slug)
        stages.append(_stage("database", "Database binding verified", 50, "complete", "Tenant-scoped runtime data read succeeded."))
        stages.append(_stage("contracts", "Business contracts inventoried", 65, "complete", f"{audit['summary']['total']} governed readiness checks evaluated."))
        adapt = _adapt_projection(
            db,
            tenant_id=str(tenant.id),
            deployment=deployment,
        )
        stages.append(_stage("adapt", "Kalp Adapt evidence inspected", 80, "complete" if adapt["status"] == "connected" else "attention", adapt["message"]))
        connections = _connection_projection(tenant, deployment, adapt)
        readiness = round(sum(item["readiness"] for item in connections) / len(connections))
        issues = [
            {
                "code": f"business_data.{item['key']}",
                "severity": "high" if item["weight"] >= 5 else "medium",
                "title": item["label"],
                "detail": item.get("hint") or item["detail"],
                "source": "business_data_audit",
            }
            for item in audit["missing"]
        ]
        normalized_adapt_findings = [
            item if isinstance(item, dict) else {"ruleId": str(item)}
            for item in adapt.get("blockingFindings") or []
        ]
        adapt_issues = [
            {
                "code": f"adapt.{str(item.get('ruleId') or 'finding').lower()}",
                "severity": "high",
                "title": f"Kalp Adapt blocker: {item.get('ruleId') or 'finding'}",
                "detail": item.get("message") or "The analyzer marked this rule as release-blocking.",
                "source": "kalp_adapt",
            }
            for item in normalized_adapt_findings
        ]
        issues = adapt_issues + issues
        if not any(item["key"] == "repository" and item["status"] == "configured" for item in connections):
            issues.insert(0, {"code": "repository.not_configured", "severity": "high", "title": "Repository not configured", "detail": "Register the governed repository for this business.", "source": "synchronization"})
        else:
            issues.insert(0, {"code": "repository.authorization_unverified", "severity": "medium", "title": "Repository authorization not verified", "detail": "A provider health observation is required before repository access is shown as connected.", "source": "synchronization"})
        if adapt["status"] != "connected":
            issues.insert(0, {"code": "adapt.report_missing", "severity": "high", "title": "Kalp Adapt report missing", "detail": "Run the deterministic analyzer and register its governed report.", "source": "kalp_adapt"})
        stages.append(_stage("finalized", "Inspection finalized", 100, "complete", f"{len(issues)} issue(s) require review."))
        job.status = "completed_with_issues" if issues else "succeeded"
        job.result_json = {
            "request": {"mode": mode, "checksum": intent_checksum},
            "progressPercentage": 100,
            "connectionReadinessPercentage": readiness,
            "stages": stages,
            "connections": connections,
            "adapt": adapt,
            "issues": issues,
            "requiresAction": bool(issues),
            "completedAt": _now(),
        }
    except Exception:
        stages.append(_stage("failed", "Inspection stopped", 100, "failed", "A tenant-scoped dependency could not be inspected."))
        job.status = "failed"
        job.result_json = {
            "request": {"mode": mode, "checksum": intent_checksum},
            "progressPercentage": 100,
            "stages": stages,
            "connections": [],
            "adapt": _adapt_projection(
                db,
                tenant_id=str(tenant.id),
                deployment=None,
            ),
            "issues": [{"code": "inspection.failed", "severity": "high", "title": "Inspection failed", "detail": "A tenant-scoped dependency could not be inspected. Review service health and retry.", "source": "synchronization"}],
            "requiresAction": True,
            "completedAt": _now(),
        }
    db.add(job)
    db.commit()
    db.refresh(job)
    return _serialize_job(job), False


def _repository_name(deployment: Any) -> str | None:
    if not deployment:
        return None
    if deployment.repo_name:
        return str(deployment.repo_name).strip().lower()
    if deployment.repo_url:
        return str(deployment.repo_url).rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").lower()
    return None


def ingest_adapt_report(
    db: Session,
    *,
    tenant_slug_or_id: str,
    actor_user_id: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug_or_id)
    if tenant is None:
        tenant = platform_repository.get_tenant_by_id(db, tenant_slug_or_id)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_slug_or_id}' was not found.")

    report = payload["canonicalReport"]
    supplied_checksum = payload["canonicalReportChecksum"]
    calculated_checksum = "sha256:" + hashlib.sha256(
        json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    if supplied_checksum != calculated_checksum:
        raise ConflictError("The Kalp Adapt canonical report checksum does not match its content.")

    target = report.get("target") or {}
    target_repository = str(target.get("repository") or "").strip().lower()
    deployment = platform_repository.get_tenant_website_deployment(db, tenant_id=str(tenant.id))
    registered_repository = _repository_name(deployment)
    if not registered_repository:
        raise ConflictError("Register the business repository before attaching a Kalp Adapt report.")
    if target_repository != registered_repository:
        raise ConflictError("The Kalp Adapt report target does not match the registered business repository.")

    analyzer = report.get("analyzer") or {}
    ruleset = report.get("ruleset") or {}
    score = report.get("overallScore")
    if not isinstance(score, (int, float)) or not 0 <= score <= 100:
        raise ConflictError("The Kalp Adapt report does not contain a valid overall score.")
    if not analyzer.get("version") or not ruleset.get("version") or not target.get("commit"):
        raise ConflictError("The Kalp Adapt report is missing analyzer, ruleset or target revision evidence.")

    job_key = f"adapt-report:{tenant.id}:{supplied_checksum}"
    existing = db.scalar(select(OperationalJobModel).where(OperationalJobModel.job_key == job_key))
    if existing:
        return sanitize((existing.result_json or {}).get("report") or {}), True

    blocking_findings = [
        {
            "ruleId": item.get("ruleId"),
            "severity": ((item.get("finding") or {}).get("severity")),
            "message": ((item.get("finding") or {}).get("message")),
            "remediationKey": ((item.get("finding") or {}).get("remediationKey")),
        }
        for item in report.get("ruleResults") or []
        if ((item.get("releaseBlocking") or {}).get("blocked") is True)
    ]
    projection = {
        "score": round(float(score), 1),
        "decision": str(report.get("decision") or "unknown"),
        "analyzerVersion": str(analyzer["version"]),
        "rulesetVersion": str(ruleset["version"]),
        "reportVersion": str(report.get("reportVersion") or "unknown"),
        "reportChecksum": supplied_checksum,
        "target": {
            "repository": target_repository,
            "branch": str(target.get("branch") or ""),
            "commit": str(target["commit"]),
            "dirty": bool(target.get("dirty")),
            "environment": str(target.get("environment") or ""),
        },
        "blockingFindings": sanitize(blocking_findings),
        "ingestedAt": _now(),
    }
    job = OperationalJobModel(
        job_key=job_key,
        category="adapt_report",
        capability=ADAPT_REPORT_CAPABILITY,
        risk_class="R0",
        status="succeeded",
        scope_type="tenant",
        tenant_id=str(tenant.id),
        requested_by=actor_user_id,
        result_json={
            "report": projection,
            "canonicalReport": sanitize(report),
            "execution": {
                "received": True,
                "detailsPersisted": False,
            },
        },
        evidence_refs=[supplied_checksum],
        correlation_id=f"adapt:{tenant.id}:{supplied_checksum[7:19]}",
    )
    db.add(job)
    db.commit()
    return projection, False


def ingest_adapt_diagnosis(
    db: Session,
    *,
    tenant_slug_or_id: str,
    actor_user_id: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug_or_id)
    if tenant is None:
        tenant = platform_repository.get_tenant_by_id(db, tenant_slug_or_id)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_slug_or_id}' was not found.")

    report_checksum = payload["canonicalReportChecksum"]
    report_job = db.scalar(
        select(OperationalJobModel).where(
            OperationalJobModel.job_key
            == f"adapt-report:{tenant.id}:{report_checksum}",
            OperationalJobModel.status == "succeeded",
        )
    )
    if report_job is None:
        raise ConflictError(
            "Register the immutable Kalp Adapt report before attaching its derived diagnosis."
        )

    diagnosis = payload["technicalDiagnosis"]
    if diagnosis.get("artifactStatus") != "DERIVED_DIAGNOSIS_NOT_SCORE_AUTHORITY":
        raise ConflictError("The technical diagnosis has an unsupported authority status.")
    if diagnosis.get("sourceReportChecksum") != report_checksum:
        raise ConflictError("The technical diagnosis does not reference the registered report checksum.")
    registered_report = (report_job.result_json or {}).get("report") or {}
    registered_target = registered_report.get("target") or {}
    target = diagnosis.get("target") or {}
    for key in ("repository", "commit", "checksum"):
        expected = str(registered_target.get(key) or "")
        observed = str(target.get(key) or "")
        if key == "checksum" and not expected:
            # Older projections did not retain the source checksum. The source
            # report checksum still binds the diagnosis to that immutable report.
            continue
        if expected and observed != expected:
            raise ConflictError(
                f"The technical diagnosis target {key} does not match the registered report."
            )
    priorities = diagnosis.get("priorities")
    unverified = diagnosis.get("unverifiedCapabilities")
    if not isinstance(priorities, list) or not isinstance(unverified, list):
        raise ConflictError("The technical diagnosis is missing prioritized or coverage records.")
    if len(priorities) > 500 or len(unverified) > 500:
        raise ConflictError("The technical diagnosis exceeds the supported record limit.")

    sanitized = sanitize(diagnosis)
    encoded = json.dumps(
        sanitized, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    if len(encoded) > 2_000_000:
        raise ConflictError("The technical diagnosis exceeds the supported payload size.")
    diagnosis_checksum = "sha256:" + hashlib.sha256(encoded).hexdigest()
    job_key = f"adapt-diagnosis:{tenant.id}:{report_checksum}:{diagnosis_checksum}"
    existing = db.scalar(
        select(OperationalJobModel).where(OperationalJobModel.job_key == job_key)
    )
    if existing:
        return sanitize((existing.result_json or {}).get("diagnosis") or {}), True

    projection = {
        **sanitized,
        "diagnosisChecksum": diagnosis_checksum,
        "ingestedAt": _now(),
    }
    job = OperationalJobModel(
        job_key=job_key,
        category="adapt_diagnosis",
        capability=ADAPT_DIAGNOSIS_CAPABILITY,
        risk_class="R0",
        status="succeeded",
        scope_type="tenant",
        tenant_id=str(tenant.id),
        requested_by=actor_user_id,
        result_json={
            "diagnosis": projection,
            "execution": {
                "received": True,
                "derivedOnly": True,
                "scoreAuthority": False,
            },
        },
        evidence_refs=[report_checksum, diagnosis_checksum],
        correlation_id=f"adapt-diagnosis:{tenant.id}:{diagnosis_checksum[7:19]}",
    )
    db.add(job)
    db.commit()
    return projection, False
