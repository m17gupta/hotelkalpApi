from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AdaptationProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenantId: str = Field(min_length=1, max_length=36)
    businessName: str = Field(min_length=2, max_length=255)
    repositoryUrl: str = Field(min_length=8, max_length=500)
    branch: str = Field(default="main", min_length=1, max_length=255)
    websiteUrl: str | None = Field(default=None, max_length=500)
    repositoryConnectionRef: str | None = Field(default=None, max_length=500)
    dataSourceMode: Literal["no_database", "mongodb", "decide_after_discovery"] = (
        "decide_after_discovery"
    )
    ownerEmail: str | None = Field(default=None, max_length=255)
    consentReadOnly: bool

    @field_validator("repositoryUrl")
    @classmethod
    def validate_repository_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        if parsed.scheme not in {"https", "ssh"}:
            raise ValueError("repositoryUrl must use an approved https or ssh URL.")
        if parsed.username or parsed.password or "@" in parsed.netloc:
            raise ValueError("repositoryUrl must not embed credentials.")
        return normalized

    @field_validator("websiteUrl")
    @classmethod
    def validate_website_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("websiteUrl must be an absolute HTTP(S) URL.")
        if parsed.username or parsed.password:
            raise ValueError("websiteUrl must not embed credentials.")
        return normalized

    @field_validator("repositoryConnectionRef")
    @classmethod
    def validate_connection_ref(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = value.strip()
        if not normalized.startswith(
            ("vault://", "github-app://", "gitlab-app://", "bitbucket-app://")
        ):
            raise ValueError(
                "repositoryConnectionRef must use an approved vault or provider-app reference."
            )
        return normalized


class AdaptationCalibrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotencyKey: str = Field(min_length=8, max_length=160)
    reason: str = Field(default="Manual calibration requested from Admin.", max_length=500)
    targetUrl: str | None = Field(default=None, max_length=500)
    checks: list[
        Literal[
            "website",
            "repository",
            "content",
            "design_tokens",
            "api_inventory",
            "data_mapping",
            "authentication",
            "kalp_compatibility",
        ]
    ] = Field(
        default_factory=lambda: [
            "website",
            "repository",
            "kalp_compatibility",
        ],
        min_length=1,
        max_length=8,
    )

    @field_validator("targetUrl")
    @classmethod
    def validate_target_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("targetUrl must be an absolute HTTP(S) URL.")
        if parsed.username or parsed.password:
            raise ValueError("targetUrl must not embed credentials.")
        return normalized

    @field_validator("checks")
    @classmethod
    def validate_unique_checks(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class AdaptationEvidenceImportRequest(BaseModel):
    """Explicit candidate handoff; reconciliation is never implicit."""

    model_config = ConfigDict(extra="forbid")

    canonicalReport: dict[str, Any]
    canonicalReportChecksum: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    sourceLabel: str = Field(default="local-adapt-run", min_length=1, max_length=160)
    reconcileFindings: bool = False


class AdaptationLocalSyncRequest(BaseModel):
    """Local manual calibration sync request."""

    model_config = ConfigDict(extra="forbid")

    canonicalReport: dict[str, Any]
    canonicalReportChecksum: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    pagePlan: dict[str, Any] | None = None
    websiteCapabilityPlan: dict[str, Any] | None = None
    technicalDiagnosis: dict[str, Any] | None = None
    sourceLabel: str = Field(default="local-adapt-run", min_length=1, max_length=160)
    reconcileFindings: bool = True
class AdaptationOwnerInputs(BaseModel):
    """Business-owned context used to plan calibration, never to calculate scores."""

    model_config = ConfigDict(extra="forbid")

    primaryGoal: str = Field(default="", max_length=500)
    websiteVertical: Literal[
        "ecommerce",
        "marketing",
        "saas",
        "hospitality",
        "publishing",
        "marketplace",
        "mixed",
        "custom",
        "undecided",
    ] = "undecided"
    featurePacks: list[str] = Field(default_factory=list, max_length=32)
    databaseAuthority: Literal[
        "business_core_postgres",
        "tenant_mongodb",
        "mixed_transitional",
        "none",
        "unknown",
    ] = "unknown"
    designPolicy: Literal[
        "preserve_exactly",
        "adapt_existing_design",
        "redesign_within_brand",
        "undecided",
    ] = "undecided"
    commerceAuthority: Literal[
        "business_core",
        "local_storefront",
        "mixed_transitional",
        "not_applicable",
        "unknown",
    ] = "unknown"
    contentAuthority: Literal[
        "business_core",
        "mongodb",
        "cms",
        "repository_files",
        "mixed_transitional",
        "unknown",
    ] = "unknown"
    notificationCadence: Literal[
        "manual",
        "source_revision",
        "daily",
        "weekly",
    ] = "source_revision"
    allowAiProposals: bool = True
    notes: str = Field(default="", max_length=1000)

    @field_validator("featurePacks")
    @classmethod
    def validate_unique_feature_packs(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for item in value:
            feature = item.strip().lower()
            if not feature or len(feature) > 80 or not feature.replace("-", "_").replace(".", "_").isalnum():
                raise ValueError("featurePacks must contain versionable capability identifiers.")
            normalized.append(feature)
        return list(dict.fromkeys(normalized))


class AdaptationIntelligenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objective: str = Field(
        default="Propose the smallest evidence-backed next adaptation work.",
        min_length=10,
        max_length=500,
    )


class AdaptationRemediationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotencyKey: str = Field(min_length=8, max_length=160)
    stage: Literal["propose", "apply"]
    findingId: str = Field(min_length=1, max_length=160)
    objective: str = Field(min_length=10, max_length=1000)
    allowedPaths: list[str] = Field(min_length=1, max_length=100)
    prohibitedPaths: list[str] = Field(default_factory=lambda: [".env", ".git"], max_length=100)
    verificationCommands: list[str] = Field(min_length=1, max_length=20)
    provider: Literal["openai_responses", "codex_cli", "fixture"] = "codex_cli"
    proposalJobId: str | None = Field(default=None, max_length=160)

    @field_validator("allowedPaths", "prohibitedPaths")
    @classmethod
    def validate_paths(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for raw in value:
            path = raw.strip().replace("\\", "/").strip("/")
            if not path or path.startswith("../") or "/../" in path:
                raise ValueError("Remediation paths must be normalized repository-relative paths.")
            normalized.append(path)
        return list(dict.fromkeys(normalized))

    @field_validator("verificationCommands")
    @classmethod
    def validate_commands(cls, value: list[str]) -> list[str]:
        commands = [item.strip() for item in value if item.strip()]
        if not commands or any(any(token in item for token in ("&&", "||", ";", "`", "$(", ">", "<")) for item in commands):
            raise ValueError("Verification commands must be explicit single commands.")
        return list(dict.fromkeys(commands))


class AdaptationRemediationApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: bool
    reason: str = Field(min_length=8, max_length=500)


class AdaptationTaskTransition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["triage", "claim", "start", "block", "submit", "reopen"]
    expectedVersion: int = Field(ge=1)
    note: str = Field(min_length=3, max_length=1000)
    assignee: str | None = Field(default=None, max_length=255)
    evidenceRefs: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("evidenceRefs")
    @classmethod
    def validate_evidence_refs(cls, value: list[str]) -> list[str]:
        refs = [item.strip() for item in value if item.strip()]
        if any(len(item) > 500 for item in refs):
            raise ValueError("Task evidence references must be 500 characters or fewer.")
        return list(dict.fromkeys(refs))
