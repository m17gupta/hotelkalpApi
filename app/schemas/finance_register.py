from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    expected_revision: int = Field(ge=0, strict=True)


class ManualExpense(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,100}$")
    amount_minor: int = Field(gt=0, le=1_000_000_000_000, strict=True)
    currency: Literal["INR"] = "INR"
    category: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=3, max_length=500)
    incurred_on: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    party_name: str | None = Field(default=None, max_length=160)
    receipt_reference: str | None = Field(default=None, max_length=200)
