"""Website editorial proposals v1. Mirrored by Business Core as a consumer contract."""
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def plain(value):
    if value is not None and (re.search(r"[<>]|javascript\s*:|data\s*:", value, re.I) or any(ord(c) < 32 and c not in "\n\t" for c in value)):
        raise ValueError("Only plain editorial text is allowed.")
    return value


class SectionCopy(Strict):
    eyebrow: str = Field(max_length=100)
    title: str = Field(max_length=180)
    body: str = Field(max_length=4000)
    ctaLabel: str = Field(min_length=1, max_length=80)
    _plain = field_validator("eyebrow", "title", "body", "ctaLabel")(plain)


class SectionPatch(Strict):
    eyebrow: str | None = Field(default=None, max_length=100)
    title: str | None = Field(default=None, max_length=180)
    body: str | None = Field(default=None, max_length=4000)
    ctaLabel: str | None = Field(default=None, min_length=1, max_length=80)
    _plain = field_validator("eyebrow", "title", "body", "ctaLabel")(plain)

    @model_validator(mode="after")
    def nonempty(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("A proposal needs at least one non-null editable field.")
        return self


class SectionSource(Strict):
    siteId: str = Field(pattern=r"^[a-z][a-z0-9-]{2,63}$")
    pageId: str = Field(pattern=r"^[a-z0-9-]{1,70}$")
    sectionId: str = Field(pattern=r"^[a-z0-9-]{1,70}$")
    sectionType: str = Field(min_length=1, max_length=40)
    themeRevisionId: str = Field(min_length=3, max_length=120)
    schemaVersion: Literal[1] = 1
    baseRevision: str = Field(min_length=1, max_length=120)
    baseChecksum: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    checksumAlgorithm: Literal["kalp-canonical-json/1"] = "kalp-canonical-json/1"
    allowedFields: list[Literal["eyebrow", "title", "body", "ctaLabel"]] = Field(min_length=4, max_length=4)
    copy: SectionCopy

    @field_validator("allowedFields")
    @classmethod
    def exact_fields(cls, value):
        if value != ["eyebrow", "title", "body", "ctaLabel"]:
            raise ValueError("Unsupported editorial fields.")
        return value


class SectionBrief(Strict):
    contractVersion: Literal[1] = 1
    tenantId: str = Field(min_length=1, max_length=100)
    source: SectionSource
    instruction: str = Field(min_length=3, max_length=2000)
    language: str = Field(min_length=2, max_length=35)
    tone: Literal["neutral", "professional", "friendly"]
    maxInputChars: int = Field(ge=256, le=16000)


class SectionOutput(Strict):
    patch: SectionPatch
    citations: list[str] = Field(min_length=1, max_length=1)
    missingInputs: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("missingInputs")
    @classmethod
    def questions(cls, value):
        for item in value:
            plain(item)
            if not item.strip() or len(item) > 300:
                raise ValueError("Questions must be bounded text.")
        return value


class SectionValidation(Strict):
    brief: SectionBrief
    output: str = Field(min_length=2, max_length=16000)


def checked_output(brief: SectionBrief, raw: str):
    output = SectionOutput.model_validate_json(raw)
    if output.citations != [brief.source.baseRevision]:
        raise ValueError("The proposal must cite the selected website revision.")
    source = " ".join(brief.source.copy.model_dump().values())
    proposed = " ".join(output.patch.model_dump(exclude_unset=True).values())
    numbers = lambda value: set(re.findall(r"\d+(?:[.,]\d+)*", value))
    if numbers(proposed) - numbers(source):
        raise ValueError("A proposal cannot introduce numeric claims.")
    return output
