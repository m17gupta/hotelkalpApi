from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


HealthStatus = Literal["unknown", "starting", "healthy", "degraded", "unhealthy", "maintenance", "stopped"]
CheckStatus = Literal["healthy", "degraded", "unhealthy", "unknown"]


class OperationalResourceReport(BaseModel):
    resource_key: str = Field(min_length=3, max_length=180, pattern=r"^[a-z0-9][a-z0-9._:-]+$")
    name: str = Field(min_length=2, max_length=255)
    resource_type: Literal["service", "worker", "queue", "database", "integration", "deployment", "website", "shared_resource"]
    service: str = Field(min_length=2, max_length=80)
    environment: str = Field(default="development", min_length=2, max_length=48)
    region: str = Field(default="local", min_length=2, max_length=48)
    scope_type: Literal["platform", "shared", "tenant", "agency"] = "platform"
    tenant_id: str | None = None
    agency_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_scope(self) -> "OperationalResourceReport":
        if self.scope_type == "tenant" and not self.tenant_id:
            raise ValueError("tenant_id is required for tenant-scoped resources")
        if self.scope_type == "agency" and not self.agency_id:
            raise ValueError("agency_id is required for agency-scoped resources")
        return self


class HealthCheckReport(BaseModel):
    key: str = Field(min_length=1, max_length=100)
    status: CheckStatus
    detail: str | None = Field(default=None, max_length=500)
    latency_ms: float | None = Field(default=None, ge=0, le=600_000)


class HealthObservationReport(BaseModel):
    observation_key: str = Field(min_length=8, max_length=200)
    resource: OperationalResourceReport
    status: HealthStatus
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    valid_for_seconds: int = Field(default=60, ge=5, le=3600)
    checks: list[HealthCheckReport] = Field(default_factory=list, max_length=30)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)
    producer: str = Field(default="kalp-operations", min_length=2, max_length=120)
    correlation_id: str | None = Field(default=None, max_length=120)


class OperationalJobApproval(BaseModel):
    expected_status: Literal["awaiting_approval"] = "awaiting_approval"
    confirm: bool
    reason: str = Field(min_length=8, max_length=500)


class OperationalJobClaim(BaseModel):
    expected_status: Literal["queued"] = "queued"
    worker_id: str = Field(min_length=3, max_length=120, pattern=r"^[a-zA-Z0-9._:-]+$")


class OperationalJobReport(BaseModel):
    expected_status: Literal["claimed", "running", "verifying", "rolling_back"]
    target_status: Literal["running", "verifying", "succeeded", "failed", "rolling_back", "rolled_back"]
    evidence: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: list[str] = Field(default_factory=list, max_length=30)


class ServerTargetRegistration(BaseModel):
    resourceKey: str = Field(min_length=3, max_length=180, pattern=r"^[a-z0-9][a-z0-9._:-]+$")
    name: str = Field(min_length=2, max_length=255)
    service: str = Field(min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9._:-]+$")
    environment: str = Field(min_length=2, max_length=48, pattern=r"^[a-zA-Z0-9._-]+$")
    region: str = Field(default="local", min_length=2, max_length=48)
    executor: Literal["pm2", "systemd"]
    executorTarget: str = Field(min_length=2, max_length=120, pattern=r"^[a-zA-Z0-9@._:-]+$")
    healthUrl: str = Field(min_length=8, max_length=500)
    serviceIdentityRef: str = Field(min_length=8, max_length=500)
    rollbackStrategy: Literal["restart_previous", "operator_intervention"]
    active: bool = True

    @model_validator(mode="after")
    def validate_references(self) -> "ServerTargetRegistration":
        if not self.serviceIdentityRef.startswith(
            ("vault://", "aws-secretsmanager://", "gcp-secretmanager://", "azure-keyvault://")
        ):
            raise ValueError("serviceIdentityRef must use an approved credential provider.")
        if not (
            self.healthUrl.startswith("https://")
            or self.healthUrl.startswith("http://127.0.0.1")
            or self.healthUrl.startswith("http://localhost")
        ):
            raise ValueError("healthUrl must use HTTPS, except for an explicit loopback target.")
        return self


class ServerRestartRequest(BaseModel):
    resourceId: str = Field(min_length=1, max_length=36)
    idempotencyKey: str = Field(min_length=8, max_length=160, pattern=r"^[a-zA-Z0-9._:-]+$")
    reason: str = Field(min_length=8, max_length=500)
    confirmTarget: str = Field(min_length=2, max_length=120)


class ServerRestartApproval(BaseModel):
    confirm: bool
    reason: str = Field(min_length=8, max_length=500)


class KcpCertificationViewport(BaseModel):
    viewport: Literal[390, 768, 1440]
    status: Literal["passed", "failed"]
    durationMs: int | None = Field(default=None, ge=0, le=3_600_000)
    checks: list[str] = Field(min_length=1, max_length=30)
    failures: list[str] = Field(default_factory=list, max_length=30)


class KcpCertificationReport(BaseModel):
    schemaVersion: Literal["1.0.0"] = "1.0.0"
    runId: str = Field(min_length=8, max_length=160, pattern=r"^[a-zA-Z0-9._:-]+$")
    provider: Literal["playwright"]
    status: Literal["passed", "failed"]
    commitSha: str = Field(pattern=r"^[0-9a-f]{40}$")
    dirty: bool
    command: str = Field(min_length=8, max_length=500)
    startedAt: datetime
    completedAt: datetime
    results: list[KcpCertificationViewport] = Field(min_length=3, max_length=3)
    evidenceBoundary: str = Field(min_length=8, max_length=500)
    environment: str = Field(default="non-production", min_length=2, max_length=48)
    validForSeconds: int = Field(default=86_400, ge=300, le=604_800)

    @model_validator(mode="after")
    def validate_certification(self) -> "KcpCertificationReport":
        if self.completedAt < self.startedAt:
            raise ValueError("completedAt must not precede startedAt")
        if sorted(item.viewport for item in self.results) != [390, 768, 1440]:
            raise ValueError("Certification requires exactly 390, 768 and 1440px")
        result_passed = all(item.status == "passed" for item in self.results)
        if (self.status == "passed") != result_passed:
            raise ValueError("Certification status must match viewport results")
        return self


class HealthCheckResult(BaseModel):
    status: Literal["healthy", "unhealthy"]
    domain: str
    response_time: float
    status_code: int
    error_message: str | None = None
    checked_at: str
    tenant_id: str
    observation_state: Literal["recorded", "missing", "invalid", "not_applicable"] | None = None
    observed_at: str | None = None
    observation_time_state: Literal["recorded", "missing", "invalid", "not_applicable"] | None = None

