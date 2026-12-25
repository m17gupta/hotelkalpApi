from datetime import date, datetime
from typing import Literal
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class EstimateLine(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9_-]+$')
    room_type_id: str = Field(min_length=1, max_length=100)
    room_count: int = Field(strict=True, ge=1, le=50)
    adults: int = Field(strict=True, ge=0, le=1000)
    children: int = Field(default=0, strict=True, ge=0, le=1000)
    meal_plan_id: str = Field(default='', max_length=100)
    meal_quantity: int | None = Field(default=None, strict=True, ge=0, le=10000)
    coupon_code: str = Field(default='', max_length=80)
    nightly_rate_override: Decimal | None = Field(default=None, gt=0, le=10000000, max_digits=14, decimal_places=2)
    manual_adjustment: Decimal = Field(default=0, max_digits=12, decimal_places=2)
    manual_adjustment_reason: str = Field(default='', max_length=500)


class EstimateInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    check_in: date
    check_out: date
    booking_source_id: str | None = Field(default=None, max_length=100)
    lines: list[EstimateLine] = Field(min_length=1, max_length=30)

    @model_validator(mode='after')
    def bounded_plan(self):
        if len({line.key for line in self.lines}) != len(self.lines): raise ValueError('Estimate line keys must be unique.')
        if sum(line.room_count for line in self.lines) > 50: raise ValueError('Estimate supports at most 50 rooms.')
        return self


class EstimateSave(EstimateInput):
    request_key: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    quote_hash: str = Field(min_length=64, max_length=64)


class EstimateAllocationPrice(BaseModel):
    index: int
    adults: int
    children: int
    quote: dict
    occupancyWithinTypeLimit: bool
    hasAdult: bool


class EstimateLinePrice(BaseModel):
    key: str
    roomTypeId: str
    roomCount: int
    mealQuantityScope: Literal['line-total-per-night']
    mealQuantity: int
    total: float
    allocations: list[EstimateAllocationPrice]


class EstimateQuote(BaseModel):
    contractVersion: Literal['hotel.estimates.v1']
    pricingOnly: Literal[True]
    availabilityChecked: Literal[False]
    inventoryReserved: Literal[False]
    currency: str
    taxBasis: Literal['net-before-invoice-tax']
    lines: list[EstimateLinePrice]
    total: float
    quoteHash: str


class SavedEstimate(BaseModel):
    id: str
    input: dict
    quote: EstimateQuote
    actorId: str
    createdAt: datetime
    action: Literal['hotel.estimate.saved']
