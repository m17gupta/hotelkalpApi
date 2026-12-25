from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Integer, JSON, MetaData, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.base import generate_uuid, utc_now


GOVERNANCE_SCHEMA = "governance_registry"


class GovernanceBase(DeclarativeBase):
    metadata = MetaData(schema=GOVERNANCE_SCHEMA)


class GovernanceAssetModel(GovernanceBase):
    __tablename__ = "assets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    key: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(48), index=True)
    name: Mapped[str] = mapped_column(String(255))
    owner: Mapped[str] = mapped_column(String(120))
    scope: Mapped[str] = mapped_column(String(48), default="platform")
    version: Mapped[str] = mapped_column(String(64))
    checksum: Mapped[str] = mapped_column(String(64))
    source_location: Mapped[str] = mapped_column(Text)
    lifecycle: Mapped[str] = mapped_column(String(48), default="active", index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    environment_policy_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    dependencies_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    removal_strategy: Mapped[str] = mapped_column(Text, default="Archive before removal.")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class GovernanceExecutionModel(GovernanceBase):
    __tablename__ = "executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    asset_id: Mapped[str] = mapped_column(String(36), index=True)
    action: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(48), index=True)
    environment: Mapped[str] = mapped_column(String(64))
    target_scope: Mapped[str] = mapped_column(String(160), default="all")
    checksum: Mapped[str] = mapped_column(String(64))
    actor_user_id: Mapped[str] = mapped_column(String(36))
    affected_records: Mapped[int] = mapped_column(Integer, default=0)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    __table_args__ = (UniqueConstraint("asset_id", "action", "checksum", "target_scope", name="uq_governance_execution_replay"),)
