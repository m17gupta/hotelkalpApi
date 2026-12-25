"""Business AI routing records; the commercial ledger remains the wallet authority."""
from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, Integer, JSON, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base, TimestampMixin, generate_uuid


class AIConnectionModel(TimestampMixin, Base):
    __tablename__ = "ai_connections"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    owner_id: Mapped[str] = mapped_column(String(36))
    ownership: Mapped[str] = mapped_column(String(16))
    authorized_users: Mapped[list] = mapped_column(JSON, default=list)
    display_name: Mapped[str] = mapped_column(String(120))
    provider: Mapped[str] = mapped_column(String(32), default="google")
    project_label: Mapped[str] = mapped_column(String(120), default="")
    state: Mapped[str] = mapped_column(String(24), default="unverified")
    credential_envelope: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_revision: Mapped[int] = mapped_column(Integer, default=1)
    version: Mapped[int] = mapped_column(Integer, default=1)
    models: Mapped[list] = mapped_column(JSON, default=list)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_message: Mapped[str | None] = mapped_column(String(255), nullable=True)


class AIDefaultModel(TimestampMixin, Base):
    __tablename__ = "ai_capability_defaults"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    # Personal overrides never become business defaults.
    scope_key: Mapped[str] = mapped_column(String(48))
    capability: Mapped[str] = mapped_column(String(16))
    selection: Mapped[dict] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[str] = mapped_column(String(36))
    __table_args__ = (UniqueConstraint("tenant_id", "scope_key", "capability", name="uq_ai_default_scope_capability"),)


class AIJobModel(TimestampMixin, Base):
    __tablename__ = "ai_generation_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    actor_id: Mapped[str] = mapped_column(String(36), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    purpose: Mapped[str] = mapped_column(String(120))
    capability: Mapped[str] = mapped_column(String(16))
    selection: Mapped[dict] = mapped_column(JSON)
    # Prompts are tenant content, never audit metadata.
    prompt: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    reservation_id: Mapped[str | None] = mapped_column(ForeignKey("credit_reservations.id"), nullable=True)
    usage: Mapped[dict] = mapped_column(JSON, default=dict)
    provider_request_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (UniqueConstraint("tenant_id", "actor_id", "idempotency_key", name="uq_ai_job_actor_key"),)


class AIOutputModel(TimestampMixin, Base):
    __tablename__ = "ai_generation_outputs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("ai_generation_jobs.id"), index=True)
    mime_type: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(String(64))
