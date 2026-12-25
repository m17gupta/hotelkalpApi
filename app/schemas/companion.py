from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CompanionProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=2, max_length=160)
    adaptationProjectId: str | None = Field(default=None, max_length=36)
    repositoryUrl: str | None = Field(default=None, max_length=500)
    branch: str = Field(default="main", min_length=1, max_length=255)
    websiteUrl: str | None = Field(default=None, max_length=500)
    constitution: dict[str, object] = Field(default_factory=dict)

    @field_validator("title", "branch", mode="after")
    @classmethod
    def strip_required(cls, value: str) -> str:
        return value.strip()


class CompanionThreadCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=2, max_length=200)
    goal: str = Field(min_length=2, max_length=2000)
    pageRef: str | None = Field(default=None, max_length=240)
    sectionRef: str | None = Field(default=None, max_length=240)
    audience: str | None = Field(default=None, max_length=500)
    desiredOutcome: str | None = Field(default=None, max_length=1000)
    constraints: list[str] = Field(default_factory=list, max_length=20)


class CompanionThreadUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=2, max_length=200)
    goal: str | None = Field(default=None, min_length=2, max_length=2000)
    status: Literal["active", "archived"] | None = None
    pageRef: str | None = Field(default=None, max_length=240)
    sectionRef: str | None = Field(default=None, max_length=240)
    audience: str | None = Field(default=None, max_length=500)
    desiredOutcome: str | None = Field(default=None, max_length=1000)
    constraints: list[str] | None = Field(default=None, max_length=20)


class CompanionTurnCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=20_000)
    inputMode: Literal["text", "dictation", "voice"] = "text"
    language: str | None = Field(default=None, max_length=40)
    attachmentRefs: list[str] = Field(default_factory=list, max_length=20)


class CompanionRespondRequest(CompanionTurnCreate):
    model_config = ConfigDict(extra="forbid")

    vertical: Literal["general", "cms", "commerce"] = "general"
    briefId: str | None = Field(default=None, pattern=r"^abr_[a-f0-9]{64}$")


class CompanionPreviewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objective: str = Field(min_length=3, max_length=2000)
    pageRef: str = Field(min_length=1, max_length=240)
    sectionRef: str = Field(min_length=1, max_length=240)
    title: str = Field(min_length=1, max_length=240)
    subtitle: str = Field(default="", max_length=1000)
    ctaLabel: str = Field(default="", max_length=120)
    ctaHref: str = Field(default="", max_length=500)
    designTokens: dict[str, str] = Field(default_factory=dict)
    sourceRevision: str | None = Field(default=None, max_length=255)


class CompanionCaseStudyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=2, max_length=240)
    clientName: str = Field(min_length=2, max_length=240)
    challenge: str = Field(min_length=3, max_length=4000)
    approach: str = Field(min_length=3, max_length=4000)
    outcomes: list[str] = Field(min_length=1, max_length=12)
    evidenceRefs: list[str] = Field(default_factory=list, max_length=20)
    sourceRevision: str | None = Field(default=None, max_length=255)


class CompanionArtifactDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool
    reason: str = Field(min_length=3, max_length=500)


class CompanionArtifactSave(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assetType: Literal["theme", "section", "layout", "page_template", "case_study"]
    name: str = Field(min_length=2, max_length=200)


class CompanionPageDraftApply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pageSlug: str = Field(min_length=1, max_length=160, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    routePath: str = Field(min_length=1, max_length=500)
    idempotencyKey: str = Field(min_length=8, max_length=200)
