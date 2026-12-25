"""Portable design packages. These are not publishable KCP releases."""
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PackageWrite(StrictModel):
    siteId: str = Field(pattern=r"^[a-z][a-z0-9-]{2,63}$")
    expectedRevisionId: str | None = Field(default=None, max_length=120)
    document: dict[str, Any]


class ExportRequest(StrictModel):
    revisionId: str = Field(min_length=3, max_length=120)
    mode: Literal["theme", "project"]


class ImportPlanRequest(StrictModel):
    siteId: str = Field(pattern=r"^[a-z][a-z0-9-]{2,63}$")
    expectedRevisionId: str = Field(min_length=3, max_length=120)
    package: dict[str, Any]


class ApplyRequest(StrictModel):
    checksum: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class AnalysisRequest(StrictModel):
    document: dict[str, Any]


class ThemeVariationCreate(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    sourceRevisionId: str = Field(min_length=3, max_length=120)
    tokens: dict[str, Any]
    verticals: list[Literal['cms', 'commerce', 'hotel', 'travel']] = Field(default_factory=lambda: ['commerce'], min_length=1, max_length=4)
