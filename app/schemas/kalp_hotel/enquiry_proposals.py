from datetime import date
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ProposalRoom(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    room_type_id: str = Field(min_length=1, max_length=100)
    count: int = Field(ge=1, le=30)
    guests_per_room: int = Field(ge=1, le=100)


class ProposalInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, allow_inf_nan=False)
    rooms: list[ProposalRoom] = Field(min_length=1, max_length=30)
    meal_plan_id: str = Field(default='', max_length=100)
    discount: Decimal = Field(default=Decimal(0), ge=0, max_digits=12, decimal_places=2)
    discount_reason: str = Field(default='', max_length=500)
    advance_requested: Decimal = Field(default=Decimal(0), ge=0, max_digits=12, decimal_places=2)
    valid_until: date
    terms: str = Field(default='', max_length=3000)

    @model_validator(mode='after')
    def valid_discount(self):
        if self.discount and not self.discount_reason:
            raise ValueError('Enter a reason for the proposal discount.')
        return self


class ProposalSave(ProposalInput):
    request_key: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    quote_hash: str = Field(min_length=64, max_length=64)
