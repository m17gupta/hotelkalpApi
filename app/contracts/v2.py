from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Generic, Literal, TypeVar
from uuid import uuid4

from pydantic import BaseModel, Field

T = TypeVar("T")


class ActorContext(BaseModel):
    tenant_id: str
    tenant_slug: str
    actor_id: str
    roles: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)


class AuditMetadata(BaseModel):
    correlation_id: str = Field(default_factory=lambda: uuid4().hex)
    audit_id: str = Field(default_factory=lambda: f"audit_{uuid4().hex}")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ApiEnvelope(BaseModel, Generic[T]):
    data: T
    meta: AuditMetadata = Field(default_factory=AuditMetadata)


class ApiError(BaseModel):
    code: str
    message: str
    correlation_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class PageMetadata(BaseModel):
    cursor: str | None = None
    next_cursor: str | None = None
    limit: int = Field(default=50, ge=1, le=200)


class CapabilityContract(BaseModel):
    key: str
    version: str = "1.0.0"
    vertical: Literal["cms", "commerce"]
    operation_class: Literal["read", "draft", "reversible", "consequential", "restricted"]
    required_permission: str
    approval_required: bool = False
    idempotent: bool = True
    dry_run_supported: bool = False
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
