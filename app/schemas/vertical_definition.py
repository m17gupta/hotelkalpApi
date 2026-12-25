from __future__ import annotations

import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


VERTICAL_DEFINITION_SCHEMA_VERSION = "1.0.0"
ELEMENT_KINDS = (
    "capability",
    "module",
    "feature",
    "plugin",
    "connector",
    "data_domain",
    "content_type",
    "workflow",
    "permission",
    "route",
    "section",
    "template",
    "theme",
    "agent",
    "adapt_profile",
)
ElementKind = Literal[
    "capability",
    "module",
    "feature",
    "plugin",
    "connector",
    "data_domain",
    "content_type",
    "workflow",
    "permission",
    "route",
    "section",
    "template",
    "theme",
    "agent",
    "adapt_profile",
]
LifecycleStatus = Literal[
    "draft", "designed", "calibrating", "pilot", "approved", "deprecated"
]
KEY_RE = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")
ELEMENT_CONFIG_KEYS: dict[str, set[str]] = {
    "capability": {"owner", "adminPath", "publicPath"},
    "module": {"adminModuleKey", "navigationGroup", "adminPath"},
    "feature": {"featureFlag"},
    "plugin": {"packageKey", "entryPoint"},
    "connector": {"providerKey", "credentialProfile", "webhookProfile"},
    "data_domain": {"authority", "collection", "samplePack", "retentionPolicy"},
    "content_type": {"collection", "adminPath", "publicProjection"},
    "workflow": {"workflowKey"},
    "permission": set(),
    "route": {"surface", "path"},
    "section": {"sectionType", "dataBinding"},
    "template": {"templateKey", "compatibleThemeKeys"},
    "theme": {"themeKey"},
    "agent": {"agentRole", "toolPolicy", "approvalPolicy"},
    "adapt_profile": {"rulesetKey"},
}


class VerticalElementReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ElementKind
    key: str = Field(min_length=2, max_length=160)
    version: str = Field(default="*", min_length=1, max_length=64)
    required: bool = True
    dependsOn: list[str] = Field(default_factory=list, max_length=50)
    config: dict[str, Any] = Field(default_factory=dict, max_length=30)
    limits: dict[str, int | float | str | bool] = Field(default_factory=dict, max_length=20)

    @model_validator(mode="after")
    def validate_identity(self):
        if not KEY_RE.fullmatch(self.key):
            raise ValueError("Element keys must be lowercase canonical identifiers.")
        identity = f"{self.kind}:{self.key}"
        if identity in self.dependsOn:
            raise ValueError("An element cannot depend on itself.")
        if len(set(self.dependsOn)) != len(self.dependsOn):
            raise ValueError("Element dependencies must be unique.")
        unsupported_config = sorted(set(self.config) - ELEMENT_CONFIG_KEYS[self.kind])
        if unsupported_config:
            raise ValueError(
                f"Unsupported configuration for element kind '{self.kind}': "
                + ", ".join(unsupported_config)
            )
        return self


class VerticalAdaptDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profileKey: str | None = Field(default=None, max_length=160)
    sourceVerticalKey: str | None = Field(default=None, max_length=120)
    pilotTenantSlug: str | None = Field(default=None, max_length=120)
    evidenceRequirements: list[str] = Field(default_factory=list, max_length=50)
    rollbackPlanRef: str | None = Field(default=None, max_length=500)


class VerticalDefinitionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal["1.0.0"] = VERTICAL_DEFINITION_SCHEMA_VERSION
    key: str = Field(min_length=2, max_length=120)
    aliases: list[str] = Field(default_factory=list, max_length=30)
    label: str = Field(min_length=2, max_length=255)
    purpose: str = Field(min_length=10, max_length=2000)
    elements: list[VerticalElementReference] = Field(default_factory=list, max_length=200)
    isolationPolicy: Literal["tenant_database", "tenant_partition"] = "tenant_database"
    adminArchetype: str | None = Field(default=None, max_length=64)
    onboardingEligible: bool = False
    infrastructureRequirements: list[str] = Field(default_factory=list, max_length=50)
    adapt: VerticalAdaptDeclaration = Field(default_factory=VerticalAdaptDeclaration)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_definition(self):
        if not KEY_RE.fullmatch(self.key):
            raise ValueError("Vertical key must be a lowercase canonical identifier.")
        aliases = [value.strip().lower() for value in self.aliases]
        if any(not KEY_RE.fullmatch(value) for value in aliases):
            raise ValueError("Vertical aliases must be lowercase canonical identifiers.")
        if self.key in aliases or len(set(aliases)) != len(aliases):
            raise ValueError("Vertical aliases must be unique and cannot repeat the key.")
        self.aliases = aliases

        identities = [f"{item.kind}:{item.key}" for item in self.elements]
        if len(set(identities)) != len(identities):
            raise ValueError("Vertical element identities must be unique.")
        known = set(identities)
        for item in self.elements:
            unknown = sorted(set(item.dependsOn) - known)
            if unknown:
                raise ValueError(
                    f"Element '{item.kind}:{item.key}' has unknown dependencies: "
                    + ", ".join(unknown)
                )
        return self


class CreateVerticalDefinitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expectedVersion: Literal[0] = 0
    definition: VerticalDefinitionDraft
    changeSummary: str = Field(default="Initial draft", max_length=500)


class ReviseVerticalDefinitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expectedVersion: int = Field(ge=1)
    definition: VerticalDefinitionDraft
    changeSummary: str = Field(min_length=3, max_length=500)


class TransitionVerticalDefinitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expectedVersion: int = Field(ge=1)
    targetStatus: LifecycleStatus
    adaptArtifactIds: list[UUID] = Field(default_factory=list, max_length=20)
    changeSummary: str = Field(min_length=3, max_length=500)
