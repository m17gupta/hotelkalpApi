from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class AgentPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(ge=0)
    enabled: bool = True
    allowedSkills: list[str] | None = Field(default=None, max_length=100)
    maxInputChars: int = Field(default=16000, ge=512, le=16000)
    delegateAgencyControl: bool = False
    reason: str = Field(min_length=5, max_length=500)


PolicyScope = Literal["platform", "agency", "business"]
