"""Explicit Hotel policy; no Commerce or Travel coupon is eligible here."""
from datetime import datetime, date
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class CouponPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, allow_inf_nan=False)
    code: str = Field(min_length=1, max_length=80, pattern=r'^[A-Za-z0-9_-]+$')
    description: str = Field(min_length=1, max_length=300)
    active: bool = False
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    discount_type: Literal['fixed', 'percent']
    value: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    applies_to: Literal['room']
    minimum_room_total: Decimal = Field(default=0, ge=0, max_digits=12, decimal_places=2)
    maximum_discount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    starts_at: datetime
    expires_at: datetime
    stay_from: date | None = None
    stay_until: date | None = None
    min_nights: int = Field(default=1, ge=1, le=366)
    room_type_ids: list[str] = Field(default_factory=list, max_length=100)
    booking_source_ids: list[str] = Field(default_factory=list, max_length=100)
    max_total_uses: int | None = Field(default=None, strict=True, ge=1, le=1000000)
    allow_pricing_rules: bool = False

    @model_validator(mode='after')
    def valid_policy(self):
        self.code = self.code.upper()
        if self.starts_at.tzinfo is None or self.expires_at.tzinfo is None:
            raise ValueError('Coupon dates require an explicit timezone.')
        if self.expires_at <= self.starts_at: raise ValueError('Coupon expiry must follow its start.')
        if self.stay_from and self.stay_until and self.stay_until < self.stay_from:
            raise ValueError('Stay date range is invalid.')
        if self.discount_type == 'percent' and self.value > 100: raise ValueError('Percentage cannot exceed 100.')
        return self


class CouponUpdate(CouponPolicy):
    revision: int = Field(ge=1)


class CouponResponse(CouponPolicy):
    id: str
    revision: int
    usedCount: int


class CouponPage(BaseModel):
    contractVersion: Literal['hotel.coupons.v1']
    items: list[CouponResponse]
    offset: int
    limit: int
    totalCatalogCount: int
    nextOffset: int | None
    eligibilityCheckedOnQuote: Literal[True]
