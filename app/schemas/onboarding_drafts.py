from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class BusinessOnboardingRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    tenant_slug: str | None = Field(default=None, alias="tenantSlug", max_length=90)
    business_name: str | None = Field(default=None, alias="businessName", max_length=120)
    vertical: str | None = Field(default=None, max_length=20)
    target_repo_name: str | None = Field(default=None, alias="targetRepoName", max_length=100)
    customizations: dict[str, Any] | None = None


class OnboardingDraftUpsert(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    draft_key: str = Field(alias="draftKey", min_length=1, max_length=160)
    stage: int = Field(default=0, ge=0, le=20)
    payload: dict[str, Any] = Field(default_factory=dict)
    proposal: dict[str, Any] | None = None
    schema_version: str = Field(default="1.0.0", alias="schemaVersion", max_length=32)
    expected_revision: int | None = Field(default=None, alias="expectedRevision", ge=1)


class OnboardingDraftComplete(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    expected_revision: int = Field(alias="expectedRevision", ge=1)
    business_id: str = Field(alias="businessId", min_length=1, max_length=36)
    business_slug: str = Field(alias="businessSlug", min_length=1, max_length=120)


class OnboardingDraftView(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    draft_key: str = Field(alias="draftKey")
    status: Literal["draft", "validated", "approved", "provisioning", "completed", "failed", "archived"]
    stage: int
    revision: int
    schema_version: str = Field(alias="schemaVersion")
    payload: dict[str, Any]
    proposal: dict[str, Any] | None
    validation: dict[str, Any]
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")


class OnboardingDraftEnvelope(BaseModel):
    data: OnboardingDraftView


class OnboardingDraftValidationEnvelope(BaseModel):
    data: OnboardingDraftView
    valid: bool
    issues: list[dict[str, str]]
