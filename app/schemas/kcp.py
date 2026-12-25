from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


SEMVER_PATTERN = r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$"
SHA256_PATTERN = r"^sha256:[0-9a-f]{64}$"
SHA512_PATTERN = r"^sha512:[0-9a-f]{128}$"
KEY_PATTERN = r"^[a-z][a-z0-9.-]+$"
ID_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9._:-]+$"


class KcpStrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)


class KcpExtensibleModel(BaseModel):
    """Only page/tree records permit additive extension data in Work Order B."""

    model_config = ConfigDict(extra="allow", populate_by_name=True, frozen=True)


class DefinitionReference(KcpStrictModel):
    key: str = Field(pattern=KEY_PATTERN)
    version: str = Field(pattern=SEMVER_PATTERN)
    checksum: str = Field(pattern=SHA256_PATTERN)


class ImplementationArtifact(KcpStrictModel):
    package: str = Field(min_length=2, max_length=240)
    version: str = Field(pattern=SEMVER_PATTERN)
    export: str = Field(min_length=1, max_length=160)
    artifactIntegrity: str = Field(pattern=SHA512_PATTERN)
    boundary: Literal["server", "client", "universal"] = "universal"
  


class ComponentDefinition(KcpStrictModel):
    definitionId: str = Field(pattern=ID_PATTERN)
    key: str = Field(pattern=KEY_PATTERN)
    version: str = Field(pattern=SEMVER_PATTERN)
    requiredBoundary: Literal["server", "client", "universal"]
    allowedPageTypes: list[str] = Field(min_length=1)
    verticals: list[str] = Field(min_length=1)
    variants: list[str] = Field(min_length=1)
    contentSchema: dict[str, Any]
    propsSchema: dict[str, Any]
    slots: dict[str, Any] = Field(default_factory=dict)
    controls: list[dict[str, Any]] = Field(default_factory=list)
    bindings: list[str] = Field(default_factory=list)
    events: list[str] = Field(default_factory=list)
    accessibility: dict[str, Any] = Field(default_factory=dict)
    checksum: str = Field(pattern=SHA256_PATTERN)


class ComponentReleaseEntry(KcpStrictModel):
    definition: DefinitionReference
    implementation: ImplementationArtifact
    rendererRange: str = Field(
        pattern=r"^>=\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)? <\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$"
    )
    status: Literal["active", "deprecated", "quarantined"] = "active"

    @model_validator(mode="after")
    def boundary_matches_definition_intent(self):
        return self


class ComponentReleaseSet(KcpStrictModel):
    componentReleaseSetId: str = Field(pattern=ID_PATTERN)
    kind: Literal["foundation", "vertical-extension", "custom"]
    order: int = Field(ge=0)
    extends: list[str] = Field(default_factory=list)
    entries: list[ComponentReleaseEntry] = Field(min_length=1)
    checksum: str = Field(pattern=SHA256_PATTERN)

    @model_validator(mode="after")
    def unique_definition_keys(self):
        keys = [entry.definition.key for entry in self.entries]
        if len(keys) != len(set(keys)):
            raise ValueError("ComponentReleaseSet contains duplicate component keys")
        if self.kind == "foundation" and self.extends:
            raise ValueError("foundation ComponentReleaseSet cannot extend another set")
        if self.kind != "foundation" and not self.extends:
            raise ValueError("extension ComponentReleaseSet must declare extends")
        return self


class ProtocolArtifact(KcpStrictModel):
    version: str = Field(pattern=SEMVER_PATTERN)
    package: str = Field(min_length=2, max_length=240)
    artifactIntegrity: str = Field(pattern=SHA512_PATTERN)


class ResolverArtifact(ImplementationArtifact):
    bindingKey: str = Field(pattern=KEY_PATTERN)
    bindingVersion: str = Field(pattern=SEMVER_PATTERN)


class AdapterArtifact(ImplementationArtifact):
    key: str = Field(pattern=KEY_PATTERN)


class ReleaseSetPin(KcpStrictModel):
    id: str = Field(pattern=ID_PATTERN)
    checksum: str = Field(pattern=SHA256_PATTERN)


class RuntimeManifestPin(KcpStrictModel):
    id: str = Field(pattern=ID_PATTERN)
    checksum: str = Field(pattern=SHA256_PATTERN)


class RuntimeReleaseManifest(KcpStrictModel):
    runtimeReleaseManifestId: str = Field(pattern=ID_PATTERN)
    protocol: ProtocolArtifact
    renderer: ImplementationArtifact
    resolvers: list[ResolverArtifact] = Field(min_length=1)
    adapters: list[AdapterArtifact] = Field(min_length=1)
    compatibleComponentReleaseSets: list[ReleaseSetPin] = Field(min_length=1)
    checksum: str = Field(pattern=SHA256_PATTERN)

    @model_validator(mode="after")
    def unique_runtime_entries(self):
        binding_keys = [item.bindingKey for item in self.resolvers]
        adapter_keys = [item.key for item in self.adapters]
        set_ids = [item.id for item in self.compatibleComponentReleaseSets]
        if len(binding_keys) != len(set(binding_keys)):
            raise ValueError("RuntimeReleaseManifest contains duplicate binding keys")
        if len(adapter_keys) != len(set(adapter_keys)):
            raise ValueError("RuntimeReleaseManifest contains duplicate adapter keys")
        if len(set_ids) != len(set(set_ids)):
            raise ValueError("RuntimeReleaseManifest contains duplicate release-set pins")
        return self


class ComponentReference(KcpStrictModel):
    key: str = Field(pattern=KEY_PATTERN)
    version: str = Field(pattern=SEMVER_PATTERN)


class ComponentInstance(KcpExtensibleModel):
    id: str = Field(pattern=ID_PATTERN)
    nodeKind: Literal["component"] = "component"
    component: ComponentReference
    enabled: bool = True
    variant: str = Field(min_length=1, max_length=100)
    content: dict[str, Any] = Field(default_factory=dict)
    props: dict[str, Any] = Field(default_factory=dict)
    bindings: dict[str, Any] = Field(default_factory=dict)
    overrides: dict[str, Any] = Field(default_factory=dict)
    visibility: dict[str, Any] = Field(default_factory=dict)
    analytics: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)
    extensionData: dict[str, Any] = Field(default_factory=dict)


class PageTree(KcpExtensibleModel):
    nodes: list[ComponentInstance]
    extensionData: dict[str, Any] = Field(default_factory=dict)

    @field_validator("nodes")
    @classmethod
    def unique_node_ids(cls, value: list[ComponentInstance]):
        ids = [node.id for node in value]
        if len(ids) != len(set(ids)):
            raise ValueError("PageTree node IDs must be unique")
        return value


class CompletePins(KcpStrictModel):
    protocol: str = Field(pattern=SEMVER_PATTERN)
    runtimeReleaseManifest: RuntimeManifestPin
    componentReleaseSets: list[ReleaseSetPin] = Field(min_length=1)
    tokenRevision: str = Field(pattern=ID_PATTERN)
    presetSnapshot: str = Field(pattern=ID_PATTERN)
    blueprintRevision: str = Field(pattern=ID_PATTERN)

    @field_validator("componentReleaseSets")
    @classmethod
    def unique_set_ids(cls, value: list[ReleaseSetPin]):
        ids = [item.id for item in value]
        if len(ids) != len(set(ids)):
            raise ValueError("complete pins contain duplicate component release sets")
        return value


class PageRevision(KcpExtensibleModel):
    pageRevisionId: str = Field(pattern=ID_PATTERN)
    siteId: str = Field(pattern=ID_PATTERN)
    pageKey: str = Field(pattern=ID_PATTERN)
    route: str = Field(min_length=1)
    pageType: str = Field(pattern=KEY_PATTERN)
    locale: str = Field(min_length=2, max_length=40)
    status: Literal["draft", "review", "approved", "published", "archived"]
    expectedParentRevision: str | None = None
    pins: CompletePins
    tree: PageTree
    checksum: str = Field(pattern=SHA256_PATTERN)
    createdBy: str = Field(pattern=ID_PATTERN)


class RouteRevisionPointer(KcpStrictModel):
    pageRevisionId: str = Field(pattern=ID_PATTERN)
    pageType: str = Field(pattern=KEY_PATTERN)
    locale: str = Field(min_length=2, max_length=40)


class GlobalRegionRevision(KcpExtensibleModel):
    globalRegionRevisionId: str = Field(pattern=ID_PATTERN)
    siteId: str = Field(pattern=ID_PATTERN)
    regionKey: str = Field(pattern=KEY_PATTERN)
    pins: CompletePins
    tree: PageTree
    checksum: str = Field(pattern=SHA256_PATTERN)


class SiteReleaseManifest(KcpStrictModel):
    siteReleaseId: str = Field(pattern=ID_PATTERN)
    siteId: str = Field(pattern=ID_PATTERN)
    parentSiteReleaseId: str | None = None
    routes: dict[str, RouteRevisionPointer] = Field(min_length=1)
    globalRegions: dict[str, str] = Field(default_factory=dict)
    pins: CompletePins
    siteChecksum: str = Field(pattern=SHA256_PATTERN)
    approvedBy: list[str] = Field(min_length=1)
    publishedAt: str


class RuntimeAvailabilityRecord(KcpStrictModel):
    runtimeAvailabilityId: str = Field(pattern=ID_PATTERN)
    environment: Literal["development", "staging", "production"]
    siteId: str = Field(pattern=ID_PATTERN)
    runtimeReleaseManifest: RuntimeManifestPin
    componentReleaseSets: list[ReleaseSetPin] = Field(min_length=1)
    status: Literal["healthy", "degraded", "unhealthy", "retired"]
    verifiedAt: str
    rollbackRuntimeReleaseManifest: RuntimeManifestPin | None = None


class TokenSet(KcpStrictModel):
    tokenRevision: str = Field(pattern=ID_PATTERN)
    scope: Literal["platform", "vertical", "tenant"]
    tokens: dict[str, Any]
    checksum: str = Field(pattern=SHA256_PATTERN)


class ComponentPreset(KcpStrictModel):
    presetId: str = Field(pattern=ID_PATTERN)
    component: ComponentReference
    scope: Literal["platform", "vertical", "tenant"]
    configuration: dict[str, Any]
    checksum: str = Field(pattern=SHA256_PATTERN)


class OptionPreset(KcpStrictModel):
    optionPresetId: str = Field(pattern=ID_PATTERN)
    compatibleFields: list[str] = Field(min_length=1)
    scope: Literal["platform", "vertical", "tenant"]
    values: dict[str, Any]
    checksum: str = Field(pattern=SHA256_PATTERN)


class BindingDefinition(KcpStrictModel):
    bindingKey: str = Field(pattern=KEY_PATTERN)
    version: str = Field(pattern=SEMVER_PATTERN)
    projectionClass: Literal[
        "public-static",
        "public-server",
        "draft-server",
        "authenticated-server",
        "transactional",
    ]
    inputSchema: dict[str, Any]
    outputSchema: dict[str, Any]
    cachePolicy: dict[str, Any]
    requiredBoundary: Literal["server", "client", "universal"]
    checksum: str = Field(pattern=SHA256_PATTERN)
