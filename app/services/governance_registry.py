from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.governance_models import GovernanceAssetModel, GovernanceExecutionModel
from app.db.models import TenantModel
from app.db.schema_registry import TABLE_GOVERNANCE
from app.services import commercial_seed

COMMERCIAL_SAMPLE_KEY = "commercial.business-samples"


def _checksum(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def commercial_sample_definition() -> dict[str, Any]:
    payload = {"seedVersion": commercial_seed.SEED_VERSION, "profiles": commercial_seed.PLAN_PROFILES,
               "serviceProfiles": ["managed-cloud", "growth-care", "business-priority"]}
    return {
        "key": COMMERCIAL_SAMPLE_KEY, "kind": "seed_set", "name": "Business commercial samples",
        "owner": "commercial-platform", "scope": "business", "version": commercial_seed.SEED_VERSION,
        "checksum": _checksum(payload), "source_location": "apps/api/app/services/commercial_seed.py",
        "lifecycle": "active", "enabled": True,
        "environment_policy_json": sorted(commercial_seed.ALLOWED_ENVIRONMENTS),
        "dependencies_json": ["commercial_plans", "commercial_accounts", "credit_wallets"],
        "removal_strategy": "Archive first; remove only records marked metadata.sample=true after impact review.",
        "metadata_json": payload,
    }


def sync_commercial_definition(db: Session) -> GovernanceAssetModel:
    definition = commercial_sample_definition()
    row = db.scalar(select(GovernanceAssetModel).where(GovernanceAssetModel.key == COMMERCIAL_SAMPLE_KEY))
    if row is None:
        row = GovernanceAssetModel(key=COMMERCIAL_SAMPLE_KEY)
    for key, value in definition.items():
        setattr(row, key, value)
    row.last_seen_at = datetime.now(UTC)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def schema_asset_definitions() -> list[dict[str, Any]]:
    definitions = []
    for item in TABLE_GOVERNANCE:
        payload = item.serialize()
        definitions.append({
            "key": f"database.table.{item.name}",
            "kind": "database_table",
            "name": item.name.replace("_", " ").title(),
            "owner": item.owner,
            "scope": "platform",
            "version": "schema-registry-v1",
            "checksum": _checksum(payload),
            "source_location": "apps/api/app/db/schema_registry.py",
            "lifecycle": "ready_to_archive" if item.lifecycle == "legacy_candidate" else "active",
            "enabled": item.auto_create,
            "environment_policy_json": ["development", "test", "testing", "staging", "production"],
            "dependencies_json": [],
            "removal_strategy": item.cleanup_impact,
            "metadata_json": payload,
        })
    return definitions


def sync_definitions(db: Session) -> list[GovernanceAssetModel]:
    definitions = [commercial_sample_definition(), *schema_asset_definitions()]
    existing = {row.key: row for row in db.scalars(select(GovernanceAssetModel))}
    now = datetime.now(UTC)
    rows = []
    for definition in definitions:
        row = existing.get(definition["key"]) or GovernanceAssetModel(key=definition["key"])
        for key, value in definition.items():
            setattr(row, key, value)
        row.last_seen_at = now
        db.add(row)
        rows.append(row)
    db.commit()
    return rows


def inventory(db: Session) -> list[dict[str, Any]]:
    rows = list(db.scalars(select(GovernanceAssetModel).order_by(GovernanceAssetModel.kind, GovernanceAssetModel.key)))
    existing_keys = {row.key for row in rows}
    for definition in [commercial_sample_definition(), *schema_asset_definitions()]:
        if definition["key"] not in existing_keys:
            rows.append(GovernanceAssetModel(id=definition["key"], **definition))
    executions = list(db.scalars(select(GovernanceExecutionModel).order_by(GovernanceExecutionModel.created_at.desc())))
    latest: dict[str, GovernanceExecutionModel] = {}
    for execution in executions:
        latest.setdefault(execution.asset_id, execution)
    expected_checksums = {
        row["key"]: row["checksum"]
        for row in [commercial_sample_definition(), *schema_asset_definitions()]
    }
    return [{
        "id": row.id, "key": row.key, "kind": row.kind, "name": row.name, "owner": row.owner,
        "scope": row.scope, "version": row.version, "checksum": row.checksum,
        "sourceLocation": row.source_location, "lifecycle": row.lifecycle, "enabled": row.enabled,
        "environmentPolicy": row.environment_policy_json or [], "dependencies": row.dependencies_json or [],
        "removalStrategy": row.removal_strategy, "details": row.metadata_json or {}, "lastAppliedAt": row.last_applied_at,
        "lastSeenAt": row.last_seen_at, "latestExecution": None if row.id not in latest else {
            "status": latest[row.id].status, "action": latest[row.id].action,
            "affectedRecords": latest[row.id].affected_records, "createdAt": latest[row.id].created_at,
        }, "drift": "current" if expected_checksums.get(row.key) == row.checksum else "review",
    } for row in rows]


def preview_commercial(db: Session, tenant_slugs: list[str] | None = None) -> list[dict[str, Any]]:
    statement = select(TenantModel).order_by(TenantModel.slug)
    if tenant_slugs:
        statement = statement.where(TenantModel.slug.in_(tenant_slugs))
    return [commercial_seed.preview_tenant(row) for row in db.scalars(statement)]


def apply_commercial(db: Session, *, environment: str, actor_user_id: str,
                     tenant_slugs: list[str] | None = None) -> dict[str, Any]:
    if environment.lower() not in commercial_seed.ALLOWED_ENVIRONMENTS:
        raise ValueError("Commercial sample application is blocked in this environment.")
    asset = sync_commercial_definition(db)
    statement = select(TenantModel).order_by(TenantModel.slug)
    if tenant_slugs:
        statement = statement.where(TenantModel.slug.in_(tenant_slugs))
    results = [commercial_seed.seed_tenant(db, tenant) for tenant in db.scalars(statement)]
    affected = sum(not row.get("skipped", False) for row in results)
    target = ",".join(sorted(tenant_slugs)) if tenant_slugs else "all"
    execution = db.scalar(select(GovernanceExecutionModel).where(
        GovernanceExecutionModel.asset_id == asset.id, GovernanceExecutionModel.action == "apply",
        GovernanceExecutionModel.checksum == asset.checksum, GovernanceExecutionModel.target_scope == target,
    ))
    if execution is None:
        db.add(GovernanceExecutionModel(
            asset_id=asset.id, action="apply", status="succeeded", environment=environment,
            target_scope=target, checksum=asset.checksum, actor_user_id=actor_user_id,
            affected_records=affected, evidence_json={"businessSlugs": [row["slug"] for row in results]},
        ))
    asset.last_applied_at = datetime.now(UTC)
    db.add(asset)
    db.commit()
    return {"assetId": asset.id, "affectedRecords": affected, "businesses": results}
