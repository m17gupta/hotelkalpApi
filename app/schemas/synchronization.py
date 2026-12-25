from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class RunSynchronizationRequest(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=160)
    mode: str = Field(default="inspect", pattern="^inspect$")


class IngestAdaptReportRequest(BaseModel):
    canonicalReport: dict[str, Any]
    canonicalReportChecksum: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    executionEnvelope: dict[str, Any]


class IngestAdaptDiagnosisRequest(BaseModel):
    canonicalReportChecksum: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    technicalDiagnosis: dict[str, Any]
