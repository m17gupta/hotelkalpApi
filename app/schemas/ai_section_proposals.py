from pydantic import Field, StrictBool, field_validator
from app.schemas.ai_connections import BillingSource
from app.schemas.ai_section_contract import Strict, plain
from app.schemas.ai_section_contract import SectionCopy


class SectionSelection(Strict):
    siteId: str = Field(pattern=r"^[a-z][a-z0-9-]{2,63}$")
    pageId: str = Field(pattern=r"^[a-z0-9-]{1,70}$")
    sectionId: str = Field(pattern=r"^[a-z0-9-]{1,70}$")
    baseRevision: str = Field(min_length=1, max_length=120)
    baseChecksum: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")


class SectionProposalCreate(SectionSelection):
    instruction: str = Field(min_length=3, max_length=2000)
    connectionId: str = Field(min_length=1, max_length=48)
    model: str = Field(min_length=1, max_length=120)
    billingSource: BillingSource
    maxCredits: int = Field(default=0, ge=0, le=1000000)


class SectionVariantSave(Strict):
    name: str = Field(min_length=1, max_length=80)
    reviewHash: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewed: StrictBool
    _plain = field_validator("name")(plain)


class SectionVariantRename(Strict):
    name: str = Field(min_length=1, max_length=80)
    _plain = field_validator("name")(plain)


class UserSectionVariantSave(SectionSelection):
    name: str = Field(min_length=1, max_length=80)
    copy: SectionCopy
    _plain = field_validator("name")(plain)


class SectionVariantUse(SectionSelection):
    variantChecksum: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    reviewed: StrictBool
