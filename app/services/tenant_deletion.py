"""Governed Business deletion planning and Operations handoff."""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from typing import Any

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.base import Base
from app.db.models import OperationalJobModel, TenantWebsiteDeploymentModel
from app.db.mongo import get_runtime_motor_database
from app.repositories import platform as platform_repository
from app.services.errors import ConflictError, NotFoundError, ValidationError


CONTRACT_VERSION = "business-deletion/v1"
CAPABILITY = "platform.business.delete"
MAX_RUNTIME_COLLECTIONS = 250


def _checksum(value: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _tenant_or_raise(db: Session, tenant_slug_or_id: str):
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug_or_id)
    if tenant is None:
        tenant = platform_repository.get_tenant_by_id(db, tenant_slug_or_id)
    if tenant is None:
        raise NotFoundError(f"Business '{tenant_slug_or_id}' was not found.")
    return tenant


def _control_plane_impact(db: Session, tenant_id: str) -> dict[str, int]:
    existing_tables = set(inspect(db.get_bind()).get_table_names())
    counts: dict[str, int] = {}
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables or "tenant_id" not in table.columns:
            continue
        if table.name == "audit_events" and "action" in table.columns:
            count = int(
                db.scalar(
                    select(func.count()).select_from(table).where(
                        table.c.tenant_id == tenant_id,
                        table.c.action != "api.request.important",
                    )
                )
                or 0
            )
        else:
            count = int(
                db.scalar(
                    select(func.count()).select_from(table).where(
                        table.c.tenant_id == tenant_id
                    )
                )
                or 0
            )
        if count:
            counts[table.name] = count
    return dict(sorted(counts.items()))


async def assess_business_deletion_impact(
    db: Session,
    settings: Settings,
    *,
    tenant_slug_or_id: str,
) -> dict[str, Any]:
    """Create a read-only, tenant-bound deletion impact projection."""
    tenant = _tenant_or_raise(db, tenant_slug_or_id)
    tenant_id = str(tenant.id)
    control_counts = _control_plane_impact(db, tenant_id)
    deployment = db.scalar(
        select(TenantWebsiteDeploymentModel).where(
            TenantWebsiteDeploymentModel.tenant_id == tenant_id
        )
    )

    runtime_collections: list[str] = []
    runtime_boundary = "not_registered"
    if tenant.mongo_db_name:
        runtime_database = get_runtime_motor_database(
            settings, database_name=tenant.mongo_db_name
        )
        names = sorted(await runtime_database.list_collection_names())
        runtime_collections = names[:MAX_RUNTIME_COLLECTIONS]
        runtime_boundary = "complete" if len(names) <= MAX_RUNTIME_COLLECTIONS else "truncated"

    impact = {
        "tenantId": tenant_id,
        "businessSlug": tenant.slug,
        "controlPlaneRecordCounts": control_counts,
        "runtimeDatabaseRegistered": bool(tenant.mongo_db_name),
        "runtimeCollectionCount": len(runtime_collections),
        "runtimeCollectionNames": runtime_collections,
        "runtimeCollectionBoundary": runtime_boundary,
        "websiteRepositoryRegistered": bool(deployment and deployment.repo_name),
        "websiteDeploymentRegistered": bool(deployment),
    }
    return {
        "contractVersion": CONTRACT_VERSION,
        "readOnly": True,
        "generatedAt": datetime.now(UTC).isoformat(),
        "business": {
            "id": tenant_id,
            "slug": tenant.slug,
            "displayName": tenant.display_name,
        },
        "impact": impact,
        "impactChecksum": _checksum(impact),
        "requiredConfirmation": tenant.slug,
        "executionAuthority": "Kalp Operations",
        "automaticExecutionAllowed": False,
    }


async def request_business_deletion(
    db: Session,
    settings: Settings,
    *,
    tenant_slug_or_id: str,
    requested_by: str,
    confirm_business_slug: str,
    expected_impact_checksum: str,
    idempotency_key: str,
    reason: str,
    purge_runtime_database: bool,
    delete_website_repository: bool,
) -> tuple[OperationalJobModel, bool]:
    impact = await assess_business_deletion_impact(
        db, settings, tenant_slug_or_id=tenant_slug_or_id
    )
    business = impact["business"]
    if confirm_business_slug != business["slug"]:
        raise ValidationError("Business confirmation does not match the canonical slug.")
    if expected_impact_checksum != impact["impactChecksum"]:
        raise ConflictError(
            "Business deletion impact changed. Review the latest impact before requesting deletion."
        )

    request = {
        "tenantId": business["id"],
        "businessSlug": business["slug"],
        "impactChecksum": impact["impactChecksum"],
        "purgeRuntimeDatabase": purge_runtime_database,
        "deleteWebsiteRepository": delete_website_repository,
        "reason": reason,
    }
    fingerprint = _checksum(request)
    job_key = f"business-deletion:{business['id']}:{idempotency_key}"
    existing = db.scalar(
        select(OperationalJobModel).where(OperationalJobModel.job_key == job_key)
    )
    if existing:
        if (existing.result_json or {}).get("requestFingerprint") != fingerprint:
            raise ConflictError(
                "Deletion idempotency key was already used with different intent."
            )
        return existing, True

    now = datetime.now(UTC).isoformat()
    row = OperationalJobModel(
        job_key=job_key,
        category="business_lifecycle",
        capability=CAPABILITY,
        risk_class="R3",
        status="awaiting_approval",
        scope_type="tenant",
        # Deliberately null: deletion Evidence must survive removal of the Tenant row.
        tenant_id=None,
        requested_by=requested_by,
        correlation_id=idempotency_key,
        result_json={
            "schemaVersion": "1.0.0",
            "request": request,
            "requestFingerprint": fingerprint,
            "impact": impact,
            "approval": {"required": True, "status": "pending"},
            "lastStage": "awaiting_approval",
            "history": [
                {"status": "awaiting_approval", "at": now, "actor": requested_by}
            ],
        },
        evidence_refs=[],
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, False


def serialize_business_deletion_request(
    row: OperationalJobModel, *, idempotent_replay: bool
) -> dict[str, Any]:
    result = row.result_json or {}
    request = result.get("request") or {}
    return {
        "contractVersion": CONTRACT_VERSION,
        "requestId": row.id,
        "status": row.status,
        "riskClass": row.risk_class,
        "business": {
            "id": request.get("tenantId"),
            "slug": request.get("businessSlug"),
        },
        "impactChecksum": request.get("impactChecksum"),
        "approvalRequired": True,
        "executionAuthority": "Kalp Operations",
        "idempotentReplay": idempotent_replay,
        "automaticExecutionAllowed": False,
    }
