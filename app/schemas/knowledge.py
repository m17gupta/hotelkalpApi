from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


KnowledgeStatus = Literal[
    "draft", "canonical", "reference", "planned", "implemented", "verified",
    "superseded", "conflicting", "stale", "archived",
]
KnowledgeVisibility = Literal["public", "shared", "internal", "agency", "business"]


class KnowledgeSpaceCreate(BaseModel):
    key: str = Field(min_length=2, max_length=160, pattern=r"^[a-z0-9][a-z0-9._-]+$")
    name: str = Field(min_length=2, max_length=255)
    category: str = Field(min_length=2, max_length=64)
    visibility: KnowledgeVisibility = "internal"
    tenant_id: str | None = None
    agency_id: str | None = None
    verticals: list[str] = Field(default_factory=list)
    description: str | None = None


class KnowledgeSourceCreate(BaseModel):
    source_key: str = Field(min_length=2, max_length=200, pattern=r"^[a-z0-9][a-z0-9._-]+$")
    name: str = Field(min_length=2, max_length=255)
    source_type: Literal["github", "filesystem", "document", "openapi", "json_schema", "database_manifest", "blueprint"]
    source_uri: str = Field(min_length=1)
    sync_mode: Literal["webhook_reconcile", "scheduled", "manual", "development_watch"] = "webhook_reconcile"
    config: dict[str, Any] = Field(default_factory=dict)


class KnowledgeDocumentUpsert(BaseModel):
    document_key: str = Field(min_length=2, max_length=255)
    source_id: str | None = None
    title: str = Field(min_length=2, max_length=500)
    summary: str | None = None
    content: str = Field(default="", max_length=2_000_000)
    category: str = Field(min_length=2, max_length=64)
    status: KnowledgeStatus = "draft"
    visibility: KnowledgeVisibility = "internal"
    owner: str = "platform"
    version: str = "1.0.0"
    source_path: str | None = None
    source_revision: str | None = None
    keywords: list[str] = Field(default_factory=list)
    verticals: list[str] = Field(default_factory=list)
    audience: list[str] = Field(default_factory=list)
    relationships: list[dict[str, Any]] = Field(default_factory=list)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    source_of_truth: bool = False
    reviewed_at: datetime | None = None


class KnowledgeReviewRequest(BaseModel):
    status: KnowledgeStatus
    reason: str = Field(min_length=3, max_length=2000)
    supersedes: list[str] = Field(default_factory=list)


class KnowledgeEditProposal(BaseModel):
    content: str = Field(min_length=1, max_length=2_000_000)
    reason: str = Field(min_length=3, max_length=2000)
    expected_checksum: str = Field(min_length=64, max_length=64)


class WebsiteReleaseCreate(BaseModel):
    release_key: str = Field(min_length=2, max_length=160)
    name: str = Field(min_length=2, max_length=255)
    version: str = Field(min_length=1, max_length=40)
    risk_class: Literal["runtime_data", "package_update", "codemod", "schema_migration", "custom_refactor"]
    manifest: dict[str, Any]
    publish: bool = False


class WebsiteManifestUpsert(BaseModel):
    manifest: dict[str, Any]


class WebsiteUpgradePlanRequest(BaseModel):
    release_id: str
    dry_run: bool = True


class WebsiteUpgradeTransition(BaseModel):
    expected_status: str
    result: dict[str, Any] = Field(default_factory=dict)
