from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.models import (
    HealthObservationModel, KnowledgeSourceModel, OperationalIncidentModel,
    OperationalJobModel, OperationalResourceModel, TenantModel,
    WebsiteInstallationModel, WebsiteReleaseModel, WebsiteUpgradeRunModel, TenantWebsiteDeploymentModel,
)
from app.schemas.operations import (
    HealthObservationReport, HealthCheckResult,
    KcpCertificationReport,
    ServerRestartRequest,
    ServerTargetRegistration,
)


PLATFORM_ROLES = {"platform_owner", "platform_admin", "super_admin", "operations_worker"}
FORBIDDEN_KEYS = re.compile(r"(secret|password|token|credential|authorization|cookie|database_url|mongo_uri|redis_url|api_key)", re.I)
SECRET_TEXT = re.compile(r"(bearer\s+[A-Za-z0-9._-]+|sk-[A-Za-z0-9_-]{10,}|mongodb(?:\+srv)?://[^\s]+|redis://[^\s]+)", re.I)
RELEASE_JOB_TRANSITIONS = {
    "claimed": {"running", "failed"},
    "running": {"verifying", "failed", "rolling_back"},
    "verifying": {"succeeded", "failed", "rolling_back"},
    "rolling_back": {"rolled_back", "failed"},
}
CLAIMABLE_JOB_CAPABILITIES = {
    "platform.review.check-evidence",
    "platform.review.check-publication",
    "ops.release.deploy",
    "adaptation.calibration.inspect",
    "adaptation.remediation.propose",
    "adaptation.remediation.apply",
    "platform.business.delete",
}
KCP_CERTIFICATION_RESOURCE_PREFIX = "certification.kcp."
SERVER_CONTROL_KIND = "governed_service_target"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def website_health_projection(db: Session) -> list[HealthCheckResult]:
    results = []
    for deployment in db.scalars(select(TenantWebsiteDeploymentModel)).all():
        metadata = deployment.metadata_json if isinstance(deployment.metadata_json, dict) else {}
        domain = deployment.production_url or metadata.get("domain") or "N/A"
        status = metadata.get("status")
        code = metadata.get("status_code")
        recorded_status = status in ("healthy", "unhealthy")
        valid_code = type(code) is int and 100 <= code <= 599
        if not isinstance(domain, str):
            observation_state = "invalid"
        elif not domain.strip() or domain.strip().lower() in {"n/a", "not applicable"}:
            observation_state = "not_applicable"
        elif code is None or (type(code) is int and code == 0):
            observation_state = "missing"
        elif not valid_code or not recorded_status:
            observation_state = "invalid"
        else:
            observation_state = "recorded"

        observed_at = metadata.get("checked_at")
        time_state = "not_applicable" if observation_state != "recorded" else "missing"
        if observation_state == "recorded" and observed_at is not None and observed_at != "":
            time_state = "invalid"
            if isinstance(observed_at, str):
                try:
                    timestamp = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
                    if timestamp.tzinfo is not None and "T" in observed_at:
                        time_state = "recorded"
                except ValueError:
                    pass
        if time_state != "recorded":
            observed_at = None

        response_time = metadata.get("response_time")
        if type(response_time) not in (float, int) or not 0 <= response_time < float("inf"):
            response_time = 0.0
        error_message = metadata.get("last_error") or metadata.get("error_message")
        if not metadata and not error_message:
            error_message = "No health check recorded yet"
        results.append(HealthCheckResult(
            status=status if recorded_status else "unhealthy",
            domain=domain if isinstance(domain, str) else "N/A",
            response_time=response_time,
            status_code=code if valid_code else 0,
            error_message=error_message if isinstance(error_message, str) else None,
            checked_at=observed_at or deployment.updated_at.isoformat(),
            tenant_id=deployment.tenant_id,
            observation_state=observation_state,
            observed_at=observed_at,
            observation_time_state=time_state,
        ))
    return results


def _safe_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if not parsed.scheme or not parsed.netloc:
            return value
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except ValueError:
        return "[REDACTED]"


def sanitize(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        return {str(key): sanitize(item, depth=depth + 1) for key, item in value.items() if not FORBIDDEN_KEYS.search(str(key))}
    if isinstance(value, list):
        return [sanitize(item, depth=depth + 1) for item in value[:100]]
    if isinstance(value, str):
        if SECRET_TEXT.search(value):
            return "[REDACTED]"
        if "://" in value:
            return _safe_url(value)[:500]
        return value[:500]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return str(value)[:500]


def serialize_server_target(row: OperationalResourceModel) -> dict[str, Any]:
    metadata = row.metadata_json or {}
    control = metadata.get("serverControl") or {}
    configured = all(
        control.get(key)
        for key in ("executor", "executorTarget", "healthUrl", "serviceIdentityRef", "rollbackStrategy")
    )
    return {
        "id": row.id,
        "resourceKey": row.resource_key,
        "name": row.name,
        "service": row.service,
        "environment": row.environment,
        "region": row.region,
        "active": row.active,
        "executor": control.get("executor"),
        "executorTarget": control.get("executorTarget"),
        "healthUrl": _safe_url(str(control.get("healthUrl") or "")),
        "rollbackStrategy": control.get("rollbackStrategy"),
        "identityStatus": "configured" if control.get("serviceIdentityRef") else "missing",
        "readiness": "ready" if configured and row.active else "configuration_required",
        "updatedAt": _utc(row.updated_at).isoformat(),
    }


def register_server_target(
    db: Session,
    *,
    payload: ServerTargetRegistration,
) -> OperationalResourceModel:
    row = db.scalar(
        select(OperationalResourceModel).where(
            OperationalResourceModel.resource_key == payload.resourceKey
        )
    )
    if row is None:
        row = OperationalResourceModel(resource_key=payload.resourceKey)
    row.name = payload.name
    row.resource_type = "service"
    row.service = payload.service
    row.environment = payload.environment
    row.region = payload.region
    row.scope_type = "platform"
    row.active = payload.active
    row.metadata_json = {
        "kind": SERVER_CONTROL_KIND,
        "serverControl": {
            "executor": payload.executor,
            "executorTarget": payload.executorTarget,
            "healthUrl": payload.healthUrl,
            "serviceIdentityRef": payload.serviceIdentityRef,
            "rollbackStrategy": payload.rollbackStrategy,
        },
    }
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def server_targets(db: Session) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(OperationalResourceModel).order_by(OperationalResourceModel.name)
    ).all()
    return [
        serialize_server_target(row)
        for row in rows
        if (row.metadata_json or {}).get("kind") == SERVER_CONTROL_KIND
    ]


def create_server_restart_job(
    db: Session,
    *,
    payload: ServerRestartRequest,
    requested_by: str,
) -> tuple[OperationalJobModel, bool]:
    target = db.get(OperationalResourceModel, payload.resourceId)
    if target is None or (target.metadata_json or {}).get("kind") != SERVER_CONTROL_KIND:
        raise HTTPException(status_code=404, detail="Allowlisted server target was not found.")
    target_data = serialize_server_target(target)
    if target_data["readiness"] != "ready":
        raise HTTPException(status_code=409, detail="Server target configuration is incomplete.")
    if payload.confirmTarget != target.service:
        raise HTTPException(status_code=422, detail="Target confirmation does not match the service.")
    job_key = f"server-restart:{target.id}:{payload.idempotencyKey}"
    existing = db.scalar(
        select(OperationalJobModel).where(OperationalJobModel.job_key == job_key)
    )
    request = {
        "resourceId": target.id,
        "resourceKey": target.resource_key,
        "service": target.service,
        "environment": target.environment,
        "executor": target_data["executor"],
        "executorTarget": target_data["executorTarget"],
        "healthUrl": target_data["healthUrl"],
        "rollbackStrategy": target_data["rollbackStrategy"],
        "reason": payload.reason,
    }
    fingerprint = hashlib.sha256(
        json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if existing:
        if (existing.result_json or {}).get("requestFingerprint") != fingerprint:
            raise HTTPException(status_code=409, detail="Restart idempotency key was reused with different intent.")
        return existing, True
    now = datetime.now(UTC).isoformat()
    row = OperationalJobModel(
        job_key=job_key,
        category="service_control",
        capability="ops.service.restart",
        risk_class="R2",
        status="awaiting_approval",
        scope_type="platform",
        requested_by=requested_by,
        correlation_id=payload.idempotencyKey,
        result_json={
            "schemaVersion": "1.0.0",
            "request": request,
            "requestFingerprint": fingerprint,
            "approval": {"required": True, "status": "pending"},
            "lastStage": "awaiting_approval",
            "history": [{"status": "awaiting_approval", "at": now, "actor": requested_by}],
        },
        evidence_refs=[],
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, False


def approve_server_restart_job(
    db: Session,
    row: OperationalJobModel,
    *,
    actor_id: str,
    reason: str,
) -> OperationalJobModel:
    if row.capability != "ops.service.restart" or row.status != "awaiting_approval":
        raise HTTPException(status_code=409, detail="Restart job is not awaiting approval.")
    if row.requested_by == actor_id:
        raise HTTPException(status_code=409, detail="Restart requests require a different approver.")
    result = dict(row.result_json or {})
    history = list(result.get("history") or [])
    now = datetime.now(UTC).isoformat()
    history.append({"status": "queued", "at": now, "actor": actor_id})
    result.update(
        {
            "approval": {
                "required": True,
                "status": "approved",
                "approvedBy": actor_id,
                "approvedAt": now,
                "reason": reason,
            },
            "lastStage": "approved",
            "history": history,
        }
    )
    row.status = "queued"
    row.result_json = result
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _observation_payload(payload: HealthObservationReport) -> dict[str, Any]:
    raw = payload.model_dump(mode="json")
    raw["resource"]["metadata"] = sanitize(raw["resource"].get("metadata", {}))
    raw["checks"] = sanitize(raw.get("checks", []))
    raw["evidence_refs"] = [item for item in sanitize(raw.get("evidence_refs", [])) if isinstance(item, str)]
    return raw


def report_observation(db: Session, payload: HealthObservationReport) -> tuple[OperationalResourceModel, HealthObservationModel, bool]:
    safe = _observation_payload(payload)
    checksum = hashlib.sha256(json.dumps(safe, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    existing = db.scalar(select(HealthObservationModel).where(HealthObservationModel.observation_key == payload.observation_key))
    if existing:
        if existing.payload_checksum != checksum:
            raise HTTPException(status_code=409, detail={"code": "OPS_JOB_CONFLICT", "message": "Observation key was reused with a different payload."})
        resource = db.get(OperationalResourceModel, existing.resource_id)
        return resource, existing, True

    body = safe["resource"]
    resource = db.scalar(select(OperationalResourceModel).where(OperationalResourceModel.resource_key == body["resource_key"]))
    if resource is None:
        resource = OperationalResourceModel(resource_key=body["resource_key"])
    for key in ("name", "resource_type", "service", "environment", "region", "scope_type", "tenant_id", "agency_id"):
        setattr(resource, key, body.get(key))
    resource.metadata_json = body.get("metadata", {})
    resource.active = True
    db.add(resource)
    db.flush()

    observed_at = _utc(payload.observed_at)
    observation = HealthObservationModel(
        observation_key=payload.observation_key, resource_id=resource.id, status=payload.status,
        observed_at=observed_at, valid_until=observed_at + timedelta(seconds=payload.valid_for_seconds),
        checks_json=safe["checks"], evidence_refs=safe["evidence_refs"], producer=payload.producer,
        correlation_id=payload.correlation_id, payload_checksum=checksum,
    )
    db.add(observation)
    db.commit()
    db.refresh(resource); db.refresh(observation)
    return resource, observation, False


def report_kcp_certification(
    db: Session,
    payload: KcpCertificationReport,
) -> tuple[HealthObservationModel, bool]:
    safe = sanitize(payload.model_dump(mode="json"))
    checksum = hashlib.sha256(
        json.dumps(safe, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    observation_key = f"kcp-certification:{payload.runId}"
    existing = db.scalar(
        select(HealthObservationModel).where(
            HealthObservationModel.observation_key == observation_key
        )
    )
    if existing:
        if existing.payload_checksum != checksum:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "OPS_CERTIFICATION_CONFLICT",
                    "message": "Certification run ID was reused with different evidence.",
                },
            )
        return existing, True

    resource_key = f"{KCP_CERTIFICATION_RESOURCE_PREFIX}{payload.environment}"
    resource = db.scalar(
        select(OperationalResourceModel).where(
            OperationalResourceModel.resource_key == resource_key
        )
    )
    if resource is None:
        resource = OperationalResourceModel(resource_key=resource_key)
    resource.name = "KCP Studio/storefront certification"
    resource.resource_type = "shared_resource"
    resource.service = "kalp-admin"
    resource.environment = payload.environment
    resource.region = "pipeline"
    resource.scope_type = "platform"
    resource.metadata_json = {
        "provider": payload.provider,
        "latestRunId": payload.runId,
        "latestCommitSha": payload.commitSha,
    }
    resource.active = True
    db.add(resource)
    db.flush()

    completed_at = _utc(payload.completedAt)
    valid = (
        payload.status == "passed"
        and not payload.dirty
        and all(item.status == "passed" for item in payload.results)
    )
    observation = HealthObservationModel(
        observation_key=observation_key,
        resource_id=resource.id,
        status="healthy" if valid else "unhealthy",
        observed_at=completed_at,
        valid_until=completed_at + timedelta(seconds=payload.validForSeconds),
        checks_json=[{"key": "kcp-certification", "evidence": safe}],
        evidence_refs=[
            f"git:{payload.commitSha}",
            "/qa-evidence/kcp-playwright.json",
        ],
        producer="kalp-admin-playwright",
        correlation_id=payload.runId,
        payload_checksum=checksum,
    )
    db.add(observation)
    db.commit()
    db.refresh(observation)
    return observation, False


def serialize_kcp_certification(
    row: HealthObservationModel,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = now or datetime.now(UTC)
    fresh = _utc(row.valid_until) >= current
    evidence = ((row.checks_json or [{}])[0]).get("evidence") or {}
    valid = row.status == "healthy" and fresh
    return {
        **evidence,
        "id": row.id,
        "fresh": fresh,
        "valid": valid,
        "validUntil": _utc(row.valid_until).isoformat(),
        "recordedAt": _utc(row.created_at).isoformat(),
        "reportedStatus": row.status,
    }


def kcp_certification_history(
    db: Session,
    *,
    environment: str = "non-production",
    limit: int = 20,
) -> list[dict[str, Any]]:
    resource = db.scalar(
        select(OperationalResourceModel).where(
            OperationalResourceModel.resource_key
            == f"{KCP_CERTIFICATION_RESOURCE_PREFIX}{environment}"
        )
    )
    if not resource:
        return []
    rows = db.scalars(
        select(HealthObservationModel)
        .where(HealthObservationModel.resource_id == resource.id)
        .order_by(HealthObservationModel.observed_at.desc())
        .limit(limit)
    ).all()
    return [serialize_kcp_certification(row) for row in rows]


def require_valid_kcp_certification(
    db: Session,
    *,
    environment: str = "non-production",
) -> dict[str, Any]:
    history = kcp_certification_history(db, environment=environment, limit=1)
    latest = history[0] if history else None
    if not latest or not latest["valid"]:
        reason = (
            "missing"
            if not latest
            else "stale"
            if not latest["fresh"]
            else "failed_or_dirty"
        )
        raise HTTPException(
            status_code=409,
            detail={
                "code": "OPS_CERTIFICATION_REQUIRED",
                "message": "A fresh, clean, passing KCP Playwright certification is required for release approval.",
                "reason": reason,
                "latest": latest,
            },
        )
    return latest


def latest_observations(db: Session) -> dict[str, HealthObservationModel]:
    latest = (
        select(HealthObservationModel.resource_id, func.max(HealthObservationModel.observed_at).label("latest"))
        .group_by(HealthObservationModel.resource_id).subquery()
    )
    rows = db.scalars(
        select(HealthObservationModel).join(
            latest,
            (HealthObservationModel.resource_id == latest.c.resource_id)
            & (HealthObservationModel.observed_at == latest.c.latest),
        )
    ).all()
    return {row.resource_id: row for row in rows}


def serialize_observation(row: HealthObservationModel | None, *, now: datetime | None = None) -> dict[str, Any] | None:
    if row is None:
        return None
    current = now or datetime.now(UTC)
    fresh = _utc(row.valid_until) >= current
    return {
        "id": row.id, "observationKey": row.observation_key,
        "status": row.status if fresh else "unknown", "reportedStatus": row.status,
        "fresh": fresh, "observedAt": _utc(row.observed_at).isoformat(),
        "validUntil": _utc(row.valid_until).isoformat(), "checks": row.checks_json or [],
        "evidenceRefs": row.evidence_refs or [], "producer": row.producer,
        "correlationId": row.correlation_id,
    }


def serialize_resource(row: OperationalResourceModel, observation: HealthObservationModel | None) -> dict[str, Any]:
    return {
        "id": row.id, "resourceKey": row.resource_key, "name": row.name,
        "resourceType": row.resource_type, "service": row.service,
        "environment": row.environment, "region": row.region, "scopeType": row.scope_type,
        "tenantId": row.tenant_id, "agencyId": row.agency_id, "active": row.active,
        "metadata": sanitize(row.metadata_json or {}), "health": serialize_observation(observation),
        "updatedAt": _utc(row.updated_at).isoformat(),
    }


def visible_resources(db: Session) -> list[dict[str, Any]]:
    latest = latest_observations(db)
    rows = db.scalars(select(OperationalResourceModel).where(OperationalResourceModel.active.is_(True)).order_by(OperationalResourceModel.name)).all()
    return [serialize_resource(row, latest.get(row.id)) for row in rows]


def overview(db: Session) -> dict[str, Any]:
    resources = visible_resources(db)
    health_counts = {state: 0 for state in ("healthy", "degraded", "unhealthy", "unknown", "maintenance", "stopped", "starting")}
    for item in resources:
        status = (item.get("health") or {}).get("status", "unknown")
        health_counts[status] = health_counts.get(status, 0) + 1
    source_rows = db.scalars(select(KnowledgeSourceModel)).all()
    source_counts: dict[str, int] = {}
    for row in source_rows:
        source_counts[row.status] = source_counts.get(row.status, 0) + 1
    return {
        "generatedAt": datetime.now(UTC).isoformat(), "scope": "platform",
        "health": {"counts": health_counts, "resources": resources},
        "fleet": {"tenantCount": db.scalar(select(func.count()).select_from(TenantModel)) or 0},
        "jobs": {"counts": _status_counts(db, OperationalJobModel)},
        "incidents": {"counts": _status_counts(db, OperationalIncidentModel)},
        "knowledge": {"sourceCount": len(source_rows), "statusCounts": source_counts},
        "releases": {
            "releaseCount": db.scalar(select(func.count()).select_from(WebsiteReleaseModel)) or 0,
            "installationCount": db.scalar(select(func.count()).select_from(WebsiteInstallationModel)) or 0,
            "upgradeCounts": _status_counts(db, WebsiteUpgradeRunModel),
            "driftCounts": _status_counts(db, WebsiteInstallationModel, field="drift_status"),
        },
    }


def command_center_projection(
    db: Session,
    *,
    permissions: set[str],
    work_limit: int = 50,
) -> dict[str, Any]:
    """Build one permission-filtered read model for the Admin Command Center.

    This projection deliberately contains semantic codes and counts rather than
    translated UI copy. It performs no mutation and exposes no request payload,
    resource metadata, evidence detail, or storage topology.
    """
    snapshot = overview(db)
    job_counts = snapshot["jobs"]["counts"]
    incident_counts = snapshot["incidents"]["counts"]
    health_counts = snapshot["health"]["counts"]

    work_items: list[dict[str, Any]] = []
    unavailable_sources: list[dict[str, str]] = [
        {
            "source": "kalp_adapt",
            "reason": "not_integrated",
        }
    ]
    if "ops.jobs.read" in permissions:
        rows = db.scalars(
            select(OperationalJobModel)
            .order_by(OperationalJobModel.updated_at.desc())
            .limit(work_limit)
        ).all()
        work_items = [
            {
                "id": row.id,
                "kind": row.category,
                "capability": row.capability,
                "status": row.status,
                "riskClass": row.risk_class,
                "scopeType": row.scope_type,
                "tenantId": row.tenant_id,
                "summary": {
                    "environment": ((row.result_json or {}).get("request") or {}).get("environment"),
                    "pageKey": ((row.result_json or {}).get("request") or {}).get("pageKey"),
                    "pageRevision": ((row.result_json or {}).get("request") or {}).get("pageRevision"),
                    "lastStage": (row.result_json or {}).get("lastStage"),
                },
                "updatedAt": _utc(row.updated_at).isoformat(),
            }
            for row in rows
        ]
    else:
        unavailable_sources.append(
            {
                "source": "operations_jobs",
                "reason": "permission_restricted",
            }
        )

    return {
        "contractVersion": "1.0.0",
        "generatedAt": snapshot["generatedAt"],
        "scope": {"type": "platform", "id": "platform_control"},
        "operationalSummary": {
            "healthCounts": health_counts,
            "tenantCount": snapshot["fleet"]["tenantCount"],
            "jobCounts": job_counts,
            "incidentCounts": incident_counts,
            "releaseCount": snapshot["releases"]["releaseCount"],
            "installationCount": snapshot["releases"]["installationCount"],
        },
        "workItems": work_items,
        "adaptFindings": [],
        "unavailableSources": unavailable_sources,
    }


def _status_counts(db: Session, model: Any, *, field: str = "status") -> dict[str, int]:
    column = getattr(model, field)
    return {str(value): int(count) for value, count in db.execute(select(column, func.count()).group_by(column)).all()}


def serialize_job(row: OperationalJobModel, *, include_request: bool = False) -> dict[str, Any]:
    result = sanitize(row.result_json or {})
    payload = {
        "id": row.id,
        "jobKey": row.job_key,
        "category": row.category,
        "capability": row.capability,
        "riskClass": row.risk_class,
        "status": row.status,
        "scopeType": row.scope_type,
        "tenantId": row.tenant_id,
        "requestedBy": row.requested_by,
        "evidenceRefs": sanitize(row.evidence_refs or []),
        "correlationId": row.correlation_id,
        "createdAt": _utc(row.created_at).isoformat(),
        "updatedAt": _utc(row.updated_at).isoformat(),
    }
    if include_request:
        payload["result"] = result
    else:
        payload["summary"] = {
            "featureCode": result.get("code") if row.capability == "commercial.capability.activate" else None,
            "businessName": result.get("businessName"),
            "reason": result.get("reason"),
            "reviewReason": result.get("reviewReason"),
            "environment": (result.get("request") or {}).get("environment"),
            "pageKey": (result.get("request") or {}).get("pageKey"),
            "pageRevision": (result.get("request") or {}).get("pageRevision"),
            "lastStage": result.get("lastStage"),
        }
    return payload


def create_studio_release_job(
    db: Session,
    *,
    tenant_id: str,
    requested_by: str,
    idempotency_key: str,
    request: dict[str, Any],
) -> tuple[OperationalJobModel, bool]:
    safe_request = sanitize(request)
    fingerprint = hashlib.sha256(
        json.dumps(safe_request, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    job_key = f"studio-release:{tenant_id}:{request['changeSetId']}:{request['environment']}"
    existing = db.scalar(select(OperationalJobModel).where(OperationalJobModel.job_key == job_key))
    if existing:
        existing_fingerprint = str((existing.result_json or {}).get("requestFingerprint") or "")
        if existing_fingerprint != fingerprint:
            raise HTTPException(
                status_code=409,
                detail={"code": "OPS_JOB_CONFLICT", "message": "Release job key was reused with a different immutable request."},
            )
        return existing, True
    production = request["environment"] == "production"
    row = OperationalJobModel(
        job_key=job_key,
        category="deployment",
        capability="ops.release.deploy",
        risk_class="R3" if production else "R2",
        status="awaiting_approval" if production else "queued",
        scope_type="tenant",
        tenant_id=tenant_id,
        requested_by=requested_by,
        correlation_id=idempotency_key,
        result_json={
            "schemaVersion": "1.0.0",
            "request": safe_request,
            "requestFingerprint": fingerprint,
            "approval": {"required": production, "status": "pending" if production else "not_required"},
            "lastStage": "requested",
            "history": [{"status": "awaiting_approval" if production else "queued", "at": datetime.now(UTC).isoformat(), "actor": requested_by}],
        },
        evidence_refs=[],
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, False


def approve_release_job(db: Session, row: OperationalJobModel, *, actor_id: str, reason: str) -> OperationalJobModel:
    if row.status != "awaiting_approval":
        raise HTTPException(status_code=409, detail={"code": "OPS_JOB_CONFLICT", "message": "Release job is not awaiting approval."})
    if row.requested_by == actor_id:
        raise HTTPException(status_code=409, detail={"code": "OPS_SELF_APPROVAL_FORBIDDEN", "message": "Production release requires a different platform approver."})
    certification = require_valid_kcp_certification(db)
    result = dict(row.result_json or {})
    history = list(result.get("history") or [])
    history.append({"status": "queued", "at": datetime.now(UTC).isoformat(), "actor": actor_id})
    result.update({
        "approval": {
            "required": True,
            "status": "approved",
            "approvedBy": actor_id,
            "reason": reason,
            "approvedAt": datetime.now(UTC).isoformat(),
            "certificationRunId": certification["runId"],
            "certificationCommitSha": certification["commitSha"],
            "certificationValidUntil": certification["validUntil"],
        },
        "lastStage": "approved",
        "history": history,
    })
    row.status = "queued"
    row.result_json = result
    db.add(row); db.commit(); db.refresh(row)
    return row


def claim_release_job(db: Session, row: OperationalJobModel, *, worker_id: str) -> OperationalJobModel:
    now = datetime.now(UTC).isoformat()
    result = dict(row.result_json or {})
    history = list(result.get("history") or [])
    history.append({"status": "claimed", "at": now, "actor": worker_id})
    result.update({"workerId": worker_id, "claimedAt": now, "lastStage": "claimed", "history": history})
    if row.capability == "adaptation.calibration.inspect":
        result["executionAvailability"] = "worker_connected"
    changed = db.execute(
        update(OperationalJobModel)
        .where(OperationalJobModel.id == row.id, OperationalJobModel.status == "queued")
        .values(status="claimed", result_json=result)
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail={"code": "OPS_JOB_CONFLICT", "message": "Operational job was already claimed or changed."})
    db.commit()
    return db.get(OperationalJobModel, row.id)


def report_release_job(
    db: Session,
    row: OperationalJobModel,
    *,
    expected_status: str,
    target_status: str,
    actor_id: str,
    evidence: dict[str, Any],
    evidence_refs: list[str],
) -> OperationalJobModel:
    if row.status != expected_status or target_status not in RELEASE_JOB_TRANSITIONS.get(expected_status, set()):
        raise HTTPException(status_code=409, detail={"code": "OPS_JOB_CONFLICT", "message": f"Invalid operational job transition: {row.status} -> {target_status}."})
    safe_evidence = sanitize(evidence)
    if row.capability == "adaptation.calibration.inspect" and target_status == "succeeded":
        from app.services.adaptations import calibration_evidence_binding_error

        binding_error = calibration_evidence_binding_error(row, safe_evidence)
        if binding_error:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "ADAPT_EVIDENCE_BINDING_MISMATCH",
                    "message": binding_error,
                },
            )
    result = dict(row.result_json or {})
    history = list(result.get("history") or [])
    history.append({"status": target_status, "at": datetime.now(UTC).isoformat(), "actor": actor_id})
    result.update({"lastStage": target_status, "lastEvidence": safe_evidence, "history": history})
    safe_refs = sanitize(evidence_refs)
    changed = db.execute(
        update(OperationalJobModel)
        .where(
            OperationalJobModel.id == row.id,
            OperationalJobModel.status == expected_status,
        )
        .values(
            status=target_status,
            result_json=result,
            evidence_refs=list(
                dict.fromkeys(
                    [
                        *(row.evidence_refs or []),
                        *[item for item in safe_refs if isinstance(item, str)],
                    ]
                )
            )[:30],
        )
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "OPS_JOB_CONFLICT", "message": "Release job changed before evidence was recorded."},
        )
    db.commit()
    updated = db.get(OperationalJobModel, row.id)
    if (
        updated
        and updated.capability == "adaptation.calibration.inspect"
        and updated.status in {"succeeded", "failed"}
    ):
        from app.services.adaptations import record_calibration_result

        record_calibration_result(db, updated)
    return updated
