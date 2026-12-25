from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ArtifactType = Literal[
    "website_theme",
    "website_package",
    "full_page",
    "section",
    "header",
    "footer",
    "menu",
    "form",
    "proposal",
    "document",
    "email",
    "social_asset",
    "presentation_asset",
    "prompt",
]
TemplateStatus = Literal["draft", "review", "approved", "deprecated", "archived"]
TemplateVisibility = Literal["platform", "shared", "tenant"]
CustomizationScope = Literal["none", "content", "tokens", "layout", "full"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class KcpReleaseReference(StrictModel):
    runtime_release_manifest_id: str = Field(alias="runtimeReleaseManifestId", min_length=3)
    component_release_set_ids: list[str] = Field(
        alias="componentReleaseSetIds", min_length=1
    )
    source_revision_id: str = Field(alias="sourceRevisionId", min_length=3)


class TemplateCreate(StrictModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9.-]+$", max_length=120)
    name: str = Field(min_length=2, max_length=160)
    summary: str = Field(min_length=2, max_length=500)
    category: str = Field(min_length=2, max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=30)
    keywords: list[str] = Field(default_factory=list, max_length=50)
    verticals: list[str] = Field(default_factory=list, max_length=30)
    artifact_type: ArtifactType = Field(alias="artifactType")
    visibility: TemplateVisibility
    customization_scope: CustomizationScope = Field(alias="customizationScope")


class TemplateRevisionCreate(StrictModel):
    version: str = Field(pattern=r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
    status: TemplateStatus = "draft"
    change_summary: str = Field(alias="changeSummary", min_length=2, max_length=500)
    payload: dict[str, Any] = Field(default_factory=dict)
    preview: dict[str, Any] = Field(default_factory=dict)
    kcp_release: KcpReleaseReference | None = Field(default=None, alias="kcpRelease")

    @model_validator(mode="after")
    def require_payload_or_kcp_reference(self):
        if not self.payload and self.kcp_release is None:
            raise ValueError("A revision requires payload or a KCP release reference.")
        return self


class TemplateUseRequest(StrictModel):
    revision_id: str = Field(alias="revisionId", min_length=3)
    target: dict[str, Any] = Field(default_factory=dict)
    customization: dict[str, Any] = Field(default_factory=dict)
