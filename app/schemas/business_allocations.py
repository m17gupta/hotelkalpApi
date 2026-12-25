from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

class BusinessAllocationWrite(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expectedRevision: int = Field(ge=0)
    primaryVertical: str = Field(pattern=r'^[a-z][a-z0-9_]{1,63}$')
    assignedPacks: list[str] = Field(min_length=1, max_length=12)
    modules: dict[str, bool] = Field(max_length=100)
    features: dict[str, bool] = Field(max_length=250)
    usagePreset: Literal['normal','mid','full']
    quotas: dict[str, int] = Field(max_length=50)
    tags: list[str] = Field(default_factory=list, max_length=20)
    reason: str = Field(min_length=3, max_length=500)

    @field_validator('assignedPacks')
    @classmethod
    def unique_packs(cls, value):
        if len(value) != len(set(value)): raise ValueError('Choose each pack once.')
        return value

    @field_validator('modules','features')
    @classmethod
    def stable_keys(cls, value):
        import re
        if any(not re.fullmatch(r'[a-z][a-z0-9._-]{1,119}', key) for key in value):
            raise ValueError('Use registered module and feature keys.')
        return value

    @field_validator('quotas')
    @classmethod
    def bounded_quotas(cls, value):
        if any(amount < 0 or amount > 1_000_000_000 for amount in value.values()):
            raise ValueError('Quota values must be bounded non-negative integers.')
        return value

    @field_validator('tags')
    @classmethod
    def business_tags(cls, value):
        import re
        normalized=[]
        for tag in value:
            item=tag.strip().lower()
            if not re.fullmatch(r'[a-z0-9][a-z0-9 _-]{0,39}',item): raise ValueError('Business labels use letters, numbers, spaces, hyphens or underscores.')
            if item not in normalized: normalized.append(item)
        return normalized
