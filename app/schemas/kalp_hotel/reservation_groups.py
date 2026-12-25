"""Contracts for one-business group reservations and independent Hotel invoices."""
from datetime import date
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

class BillTo(StrictModel):
    profile_id: str | None = Field(default=None,max_length=120)
    name: str = Field(min_length=1,max_length=160)
    address: str = Field(default='',max_length=1000)
    email: str = Field(default='',max_length=160)
    phone: str = Field(default='',max_length=40)
    gstin: str = Field(default='',max_length=40)
    @model_validator(mode='after')
    def valid_name(self):
        if not self.name.strip(): raise ValueError('Enter the bill-to name.')
        return self

class RoomAllocation(StrictModel):
    key: str = Field(min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')
    room_type_id: str = Field(min_length=1,max_length=100)
    room_number: str | None = None
    guest_name: str = Field(default='',max_length=160)
    registration_pending: bool = False
    check_in: date
    check_out: date
    adults: int = Field(default=1,ge=1,le=100)
    children: int = Field(default=0,ge=0,le=100)
    quote_source: Literal['room_type','room_rate'] = 'room_type'
    nightly_rate_override: Decimal | None = Field(default=None, gt=0, le=10000000, max_digits=14, decimal_places=2)
    manual_adjustment: Decimal = Field(default=0,max_digits=12,decimal_places=2)
    manual_adjustment_reason: str = Field(default='',max_length=500)
    meal_quantity: int | None = Field(default=None, strict=True, ge=0, le=10000)
    coupon_code: str = Field(default="", max_length=80)
    meal_plan_id: str = ''
    customer_id: str | None = None
    co_guests: list[dict] = Field(default_factory=list,max_length=100)
    status: Literal['pending','confirmed','cancelled'] = 'confirmed'
    @model_validator(mode='after')
    def guest_registration(self):
        if self.registration_pending:
            if self.guest_name.strip() or self.customer_id or self.co_guests:
                raise ValueError('Pending guest registration cannot include assigned guest identities.')
        elif not self.guest_name.strip():
            raise ValueError('Enter the room guest name or explicitly mark registration pending.')
        return self

class ReservationGroupInput(StrictModel):
    request_key: str = Field(min_length=8,max_length=80,pattern=r'^[A-Za-z0-9_-]+$')
    revision: int = Field(default=0,ge=0)
    reference: str = Field(min_length=1,max_length=100)
    payer: BillTo
    booking_source_id: str = Field(min_length=1,max_length=100)
    booking_source_detail: str = Field(default='',max_length=500)
    expected_guests: int = Field(ge=0,le=1000)
    allocations: list[RoomAllocation] = Field(min_length=1,max_length=30)
    quote_hash: str | None = None
    @model_validator(mode='after')
    def unique_allocations(self):
        keys=[row.key for row in self.allocations]
        if len(keys)!=len(set(keys)): raise ValueError('Room allocation keys must be unique.')
        if sum(row.adults+row.children for row in self.allocations if row.status!='cancelled')!=self.expected_guests:
            raise ValueError('Allocate the expected guest count across the active rooms.')
        return self

class ManualLine(StrictModel):
    description: str = Field(min_length=1,max_length=240)
    details: str = Field(default='',max_length=1000)
    quantity: Decimal = Field(gt=0,le=10000,max_digits=12,decimal_places=3)
    unit_price: Decimal = Field(ge=0,le=10000000,max_digits=14,decimal_places=2)

class ManualInvoiceInput(StrictModel):
    billing_kind: Literal["hotel", "food"] = "hotel"
    expected_source_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    request_key: str = Field(min_length=8,max_length=80,pattern=r'^[A-Za-z0-9_-]+$')
    revision: int = Field(default=0,ge=0)
    reference: str = Field(min_length=1,max_length=100)
    payer: BillTo
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    lines: list[ManualLine] = Field(min_length=1,max_length=100)
    notes: str = Field(default='',max_length=3000)
    gst_enabled: bool | None = None
    independent_charges: bool = False

class IssueInvoice(StrictModel):
    source_hash: str
    confirm_net_charges: bool
