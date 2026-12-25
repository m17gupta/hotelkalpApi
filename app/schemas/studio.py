from __future__ import annotations

from typing import Any, Literal
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StudioStrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class StudioDataSource(StudioStrictModel):
    kind: Literal["none", "static", "cms", "catalog", "category", "collection", "search", "form"] = "none"
    reference: str | None = Field(default=None, max_length=160)
    query: dict[str, str | int | float | bool | list[str]] = Field(default_factory=dict)
    limit: int | None = Field(default=None, ge=1, le=100)


class StudioControl(StudioStrictModel):
    path: str = Field(min_length=1, max_length=180)
    label: str = Field(min_length=1, max_length=180)
    group: Literal["content", "colors", "font", "layout", "binding"]
    control: Literal["text", "textarea", "number", "toggle", "color", "json", "resource-reference", "reference-list"]
    valueType: Literal["string", "number", "boolean", "object", "array", "localized", "reference"]
    authority: str = Field(min_length=1, max_length=100)
    readOnly: bool = False


class StudioSection(StudioStrictModel):
    id: str = Field(min_length=1, max_length=160, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    type: str = Field(min_length=2, max_length=120, pattern=r"^[a-z][a-z0-9.-]+$")
    version: Literal["1.0.0"] = "1.0.0"
    enabled: bool = True
    variant: str = Field(default="default", min_length=1, max_length=80)
    props: dict[str, Any] = Field(default_factory=dict)
    # Legacy storefronts legitimately store ordered arrays here.  Studio's
    # read model must not coerce or discard that renderer-owned shape.
    content: Any = Field(default_factory=dict)
    dataSource: StudioDataSource = Field(default_factory=StudioDataSource)
    visibility: dict[str, Any] = Field(default_factory=dict)
    style: dict[str, Any] = Field(default_factory=dict)
    analytics: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)
    adminTitle: str | None = Field(default=None, max_length=180)
    componentKey: str | None = Field(default=None, max_length=180)
    rendererSelector: str | None = Field(default=None, max_length=240)
    mappingDecision: Literal["wrap", "preserve-custom"] | None = None
    dataAuthority: str | None = Field(default=None, max_length=100)
    editablePaths: list[str] = Field(default_factory=list, max_length=100)
    controls: list[StudioControl] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_source_reference(self):
        if self.dataSource.kind in {"category", "collection", "form"} and not self.dataSource.reference:
            raise ValueError(f"dataSource.reference is required for {self.dataSource.kind} sections")
        return self


class StudioChangeOperation(StudioStrictModel):
    operation: Literal["add_section", "remove_section", "reorder_sections", "update_section_content", "update_section_props", "update_section_style", "update_theme_token"]
    sectionId: str | None = Field(default=None, max_length=160)
    section: StudioSection | None = None
    orderedSectionIds: list[str] | None = None
    content: Any = None
    props: dict[str, Any] | None = None
    style: dict[str, Any] | None = None
    token: Literal["color.primary", "color.secondary", "font.heading", "font.body", "radius.card"] | None = None
    value: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def validate_operation_shape(self):
        if self.operation == "add_section" and self.section is None:
            raise ValueError("section is required for add_section")
        if self.operation == "reorder_sections" and not self.orderedSectionIds:
            raise ValueError("orderedSectionIds is required for reorder_sections")
        if self.operation == "update_section_content" and (not self.sectionId or self.content is None):
            raise ValueError("sectionId and content are required for update_section_content")
        if self.operation == "update_section_props" and (not self.sectionId or self.props is None):
            raise ValueError("sectionId and props are required for update_section_props")
        if self.operation == "remove_section" and not self.sectionId:
            raise ValueError("sectionId is required for remove_section")
        if self.operation == "update_section_style" and (not self.sectionId or self.style is None):
            raise ValueError("sectionId and style are required for update_section_style")
        if self.operation == "update_theme_token" and (not self.token or self.value is None):
            raise ValueError("token and value are required for update_theme_token")
        if self.operation == "update_theme_token" and self.token and self.value is not None:
            if self.token.startswith("color.") and not re.fullmatch(r"#[0-9a-fA-F]{3,8}", self.value):
                raise ValueError("Theme colors must be hexadecimal values.")
            if self.token.startswith("font.") and (len(self.value) > 100 or re.search(r"[;{}<>]", self.value)):
                raise ValueError("Theme font references contain unsupported characters.")
        return self


class StudioAiProposalRequest(StudioStrictModel):
    pageKey: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=3, max_length=4000)
    sectionId: str | None = Field(default=None, max_length=160)


class StudioReleaseCreate(StudioStrictModel):
    changeSetId: str = Field(min_length=12, max_length=160)
    environment: Literal["staging", "production"] = "production"
    idempotencyKey: str = Field(min_length=8, max_length=160, pattern=r"^[a-zA-Z0-9._:-]+$")


class StudioChangeSetCreate(StudioStrictModel):
    pageKey: str = Field(min_length=1, max_length=160)
    pageRecordId: str | None = Field(default=None, min_length=1, max_length=160)
    expectedChecksum: str = Field(min_length=64, max_length=64)
    title: str = Field(min_length=3, max_length=180)
    operations: list[StudioChangeOperation] = Field(min_length=1, max_length=100)
    citations: list[str] = Field(default_factory=list, max_length=50)
    origin: Literal["human", "ai_proposal"] = "human"

    @field_validator("citations")
    @classmethod
    def unique_citations(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("citations must be unique")
        return value


class StudioChangeSetTransition(StudioStrictModel):
    expectedVersion: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=500)


class StudioCompatibilityComponent(StudioStrictModel):
    key: str = Field(min_length=2, max_length=120, pattern=r"^[a-z][a-z0-9.-]+$")
    version: str = Field(pattern=r"^\d+\.\d+(?:\.\d+)?$")
    editableFields: list[str] = Field(default_factory=list, max_length=100)
    dataSourceKinds: list[Literal["none", "static", "cms", "catalog", "category", "collection", "search", "form"]] = Field(default_factory=list)
    motion: Literal["none", "css", "library", "custom"] = "none"
    motionAdapter: str | None = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def custom_motion_requires_adapter(self):
        if self.motion == "custom" and not self.motionAdapter:
            raise ValueError("motionAdapter is required when motion is custom")
        return self


class StudioCompatibilityManifest(StudioStrictModel):
    manifestVersion: Literal["1.0.0"] = "1.0.0"
    projectKey: str = Field(min_length=2, max_length=160, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    framework: Literal["nextjs"]
    frameworkVersion: str = Field(min_length=1, max_length=40)
    pageContractVersion: str = Field(min_length=1, max_length=40)
    componentRelease: str = Field(min_length=2, max_length=160)
    supportedOperations: list[Literal["add_section", "remove_section", "reorder_sections", "update_section_content", "update_section_props", "update_section_style", "update_theme_token"]] = Field(default_factory=list)
    components: list[StudioCompatibilityComponent] = Field(min_length=1, max_length=300)
    previewBridge: bool = False
    repositoryRef: str | None = Field(default=None, max_length=300)

    @field_validator("components")
    @classmethod
    def unique_component_keys(cls, value: list[StudioCompatibilityComponent]) -> list[StudioCompatibilityComponent]:
        keys = [item.key for item in value]
        if len(keys) != len(set(keys)):
            raise ValueError("component keys must be unique")
        return value


class StudioFixtureBusiness(StudioStrictModel):
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    name: str = Field(min_length=2, max_length=160)
    industry: str = Field(min_length=2, max_length=200)
    verticals: list[Literal["cms", "commerce", "ecommerce"]] = Field(min_length=1)
    defaultLocale: str = Field(pattern=r"^[a-z]{2}(?:-[A-Z]{2})?$")
    defaultCurrency: str = Field(pattern=r"^[A-Z]{3}$")
    timezone: str = Field(min_length=3, max_length=80)


class StudioFixtureManifest(StudioStrictModel):
    fixtureVersion: Literal["1.1.0"]
    studioContractVersion: Literal["1.0.0"]
    pageContractVersion: Literal["2.0.0"]
    seedKey: Literal["kalp-ai-commerce-demo-v1"]
    business: StudioFixtureBusiness
    templateKey: Literal["kalp-ecommerce-v1"]
    pageKeys: list[str] = Field(min_length=1)
    requiredPolicyKeys: list[Literal["privacy-policy", "terms", "shipping-policy", "returns-refunds", "cookie-policy"]] = Field(min_length=5)
    collections: list[str] = Field(min_length=1)
    knowledgeDocumentKeys: list[str] = Field(min_length=1)
