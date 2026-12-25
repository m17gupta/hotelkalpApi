from datetime import date
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class CreatePricingRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_key: str | None = Field(default=None,min_length=8,max_length=100,pattern=r'^[A-Za-z0-9_-]+$')
    application_mode: Literal['reference','automatic'] | None = None
    room_type_id: str
    type: str
    label: str
    threshold: int
    unit: str
    discount: float
    enabled: bool = True
    adjustment_mode: Literal["fixed_rate", "amount", "percent"] = "percent"
    adjustment_value: float = Field(default=0, ge=-100000000, le=100000000)
    start_date: date | None = None
    end_date: date | None = None
    weekdays: list[int] = Field(default_factory=list, max_length=7)
    priority: int = Field(default=0, ge=-1000, le=1000)
    minimum_occupancy: int = Field(default=1, ge=1, le=100)
    maximum_occupancy: int | None = Field(default=None, ge=1, le=100)

    @model_validator(mode="after")
    def coherent_calendar(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("End date must follow start date")
        if len(self.weekdays) != len(set(self.weekdays)) or any(day < 0 or day > 6 for day in self.weekdays):
            raise ValueError("Weekdays must be unique values from 0 to 6")
        if self.maximum_occupancy is not None and self.maximum_occupancy < self.minimum_occupancy:
            raise ValueError("Maximum occupancy must be at least minimum occupancy")
        if self.adjustment_mode == "fixed_rate" and self.adjustment_value <= 0:
            raise ValueError("Fixed rate must be positive")
        return self


class UpdatePricingRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_revision: int | None = Field(default=None,ge=0)
    application_mode: Literal['reference','automatic'] | None = None
    id: str
    room_type_id: str | None = None
    type: str | None = None
    label: str | None = None
    threshold: int | None = None
    unit: str | None = None
    discount: float | None = None
    enabled: bool | None = None
    adjustment_mode: Literal["fixed_rate", "amount", "percent"] | None = None
    adjustment_value: float | None = Field(default=None, ge=-100000000, le=100000000)
    start_date: date | None = None
    end_date: date | None = None
    weekdays: list[int] | None = Field(default=None, max_length=7)
    priority: int | None = Field(default=None, ge=-1000, le=1000)
    minimum_occupancy: int | None = Field(default=None, ge=1, le=100)
    maximum_occupancy: int | None = Field(default=None, ge=1, le=100)


class PricingRuleResponse(BaseModel):
    id: str
    room_type_id: str
    type: str
    label: str
    threshold: int
    unit: str
    discount: float
    enabled: bool
    created_at: str
    updated_at: str
