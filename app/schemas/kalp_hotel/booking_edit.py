from datetime import date
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class BookingEdit(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    room_id: str | None = Field(default=None, min_length=1, max_length=120)
    check_in: date | None = None
    check_out: date | None = None
    adults: int | None = Field(default=None, ge=1, le=100)
    children: int | None = Field(default=None, ge=0, le=100)
    meal_quantity: int | None = Field(default=None, strict=True, ge=0, le=10000)
    meal_plan_id: str | None = Field(default=None, max_length=100)
    guest_name: str | None = Field(default=None, min_length=1, max_length=160)
    booking_source_id: str | None = Field(default=None, min_length=1, max_length=120)
    booking_source_detail: str | None = Field(default=None, max_length=500)
    special_requests: str | None = Field(default=None, max_length=2000)
    nightly_rate_override: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    rate_override_reason: str | None = Field(default=None, min_length=3, max_length=500)
    clear_rate_override: bool = False
    expected_source_hash: str | None = Field(default=None, min_length=64, max_length=64)

    @model_validator(mode='after')
    def rate_change(self):
        if self.clear_rate_override and self.nightly_rate_override is not None:
            raise ValueError('Choose a booking rate or restore configured rates, not both.')
        if (self.nightly_rate_override is not None or self.clear_rate_override) and not self.rate_override_reason:
            raise ValueError('Explain the booking-specific rate change.')
        if self.rate_override_reason and self.nightly_rate_override is None and not self.clear_rate_override:
            raise ValueError('Provide a booking rate or explicitly restore configured rates.')
        return self
