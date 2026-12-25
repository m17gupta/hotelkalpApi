"""Consumer contract for Intelligence content-draft/v1; CMS owns saved records."""
from typing import Literal
from pydantic import Field, StrictBool, field_validator
from app.schemas.ai_connections import StrictModel, BillingSource


class ContentDraftCreate(StrictModel):
    task: Literal["rewrite", "translate"] = "rewrite"
    targetLocale: str | None = Field(default=None, min_length=2, max_length=35, pattern=r"^[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*$")
    pageSlug: str = Field(min_length=1, max_length=255, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    revisionId: str = Field(min_length=1, max_length=100)
    checksum: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    blockId: str | None = Field(default=None, max_length=100)
    instruction: str = Field(min_length=3, max_length=2000)
    connectionId: str = Field(min_length=1, max_length=48)
    model: str = Field(min_length=1, max_length=120)
    billingSource: BillingSource
    maxCredits: int = Field(default=0, ge=0, le=1000000)


class ContentDraft(StrictModel):
    title: str = Field(min_length=2, max_length=255)
    seoTitle: str = Field(min_length=2, max_length=255)
    seoDescription: str = Field(min_length=3, max_length=1000)
    bodyText: str | None = Field(default=None, max_length=6000)
    citations: list[str] = Field(min_length=1, max_length=1)
    missingInputs: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("title", "seoTitle", "seoDescription", "bodyText")
    @classmethod
    def plain_text(cls, value):
        if value and ("<" in value or ">" in value or any(ord(c) < 32 and c not in "\n\t" for c in value)):
            raise ValueError("Only plain text is supported.")
        return value

    @field_validator("missingInputs")
    @classmethod
    def bounded_questions(cls, value):
        if any(not item.strip() or len(item) > 300 for item in value):
            raise ValueError("Clarification questions must be bounded text.")
        return value


class ContentDraftSave(StrictModel):
    reviewed: StrictBool
    reviewHash: str = Field(pattern=r"^[a-f0-9]{64}$")


class ContentDraftPreview(StrictModel):
    contractVersion: Literal[1] = 1
    businessId: str
    jobId: str
    status: str
    source: dict
    task: Literal["rewrite", "translate"] = "rewrite"
    sourceLanguage: str | None = None
    language: str | None = None
    draft: ContentDraft | None = None
    reviewHash: str | None = None
    saveAllowed: bool = False
    factsVerified: Literal[False] = False
    message: str
