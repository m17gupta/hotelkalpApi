from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class AgentBriefCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skillId: str = Field(min_length=1, max_length=100)
    schemaVersion: Literal[1]
    answers: dict[str, Annotated[str, StringConstraints(strict=True, max_length=4000)]] = Field(max_length=30)
    status: Literal["draft", "ready"] = "ready"
