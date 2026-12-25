from decimal import Decimal
from typing import Optional, Literal
from pydantic import Field
from app.schemas.kalp_hotel.request_base import HotelRequest as BaseModel
from app.schemas.kalp_hotel.visit_purpose import VisitPurpose


class CreateBookingRequest(BaseModel):
    visit_purpose: VisitPurpose | None = Field(default=None, exclude_if=lambda value: value is None)
    registration_pending: bool = False
    apply_base_quote: bool = False
    nightly_rate_override: Decimal | None = Field(default=None, gt=0, le=10000000, max_digits=14, decimal_places=2)
    manual_adjustment: float = 0
    manual_adjustment_reason: str = ""
    quote_source: Literal["room_type", "room_rate"] = "room_type"
    base_quote_hash: str | None = None
    arrival_time: str | None = None
    departure_time: str | None = None
    guest_name: str
    guest_email: str
    guest_phone: str
    room_type_id: str
    room_type_name: str
    room_number: Optional[str] = None
    booking_ref: Optional[str] = None
    pin: Optional[str] = None
    check_in: str
    check_out: str
    nights: int
    adults: int
    children: int = 0
    meal_quantity: int | None = Field(default=None, strict=True, ge=0, le=10000)
    coupon_code: str = Field(default="", max_length=80)
    meal_plan_id: str = ""
    meal_plan_code: str = ""
    total_room_cost: float = 0.0
    total_meal_cost: float = 0.0
    grand_total: float = 0.0
    status: str = "pending"
    booking_source_id: str | None = None
    booking_source_detail: str | None = None
    booking_source: Optional[str] = None
    special_requests: Optional[str] = None
    early_check_in: bool = False
    late_check_out: bool = False
    primary_aadhar_no: Optional[str] = None
    primary_aadhar_file_url: Optional[str] = None
    co_guests: Optional[list[dict]] = None
    customer_id: Optional[str] = None


class UpdateBookingRequest(BaseModel):
    visit_purpose: VisitPurpose | None = Field(default=None, exclude_if=lambda value: value is None)
    id: str
    apply_base_quote: bool = False
    nightly_rate_override: Decimal | None = Field(default=None, gt=0, le=10000000, max_digits=14, decimal_places=2)
    manual_adjustment: float = 0
    manual_adjustment_reason: str = ""
    quote_source: Literal["room_type", "room_rate"] = "room_type"
    base_quote_hash: str | None = None
    arrival_time: str | None = None
    departure_time: str | None = None
    booking_ref: str | None = None
    pin: str | None = None
    guest_name: str | None = None
    guest_email: str | None = None
    guest_phone: str | None = None
    room_type_id: str | None = None
    room_type_name: str | None = None
    room_number: str | None = None
    check_in: str | None = None
    check_out: str | None = None
    nights: int | None = None
    adults: int | None = None
    children: int | None = None
    meal_quantity: int | None = Field(default=None, strict=True, ge=0, le=10000)
    coupon_code: str = Field(default="", max_length=80)
    meal_plan_id: str | None = None
    meal_plan_code: str | None = None
    total_room_cost: float | None = None
    total_meal_cost: float | None = None
    grand_total: float | None = None
    status: str | None = None
    booking_source_id: str | None = None
    booking_source_detail: str | None = None
    booking_source: str | None = None
    special_requests: str | None = None
    early_check_in: bool | None = None
    late_check_out: bool | None = None
    primary_aadhar_no: str | None = None
    primary_aadhar_file_url: str | None = None
    co_guests: list[dict] | None = None
    customer_id: str | None = None


class BookingResponse(BaseModel):
    visit_purpose: VisitPurpose | None = Field(default=None, exclude_if=lambda value: value is None)
    id: str
    apply_base_quote: bool = False
    nightly_rate_override: Decimal | None = Field(default=None, gt=0, le=10000000, max_digits=14, decimal_places=2)
    manual_adjustment: float = 0
    manual_adjustment_reason: str = ""
    quote_source: Literal["room_type", "room_rate"] = "room_type"
    base_quote_hash: str | None = None
    arrival_time: str | None = None
    departure_time: str | None = None
    guest_name: str
    guest_email: str
    guest_phone: str
    room_type_id: str
    room_type_name: str
    room_number: str | None
    check_in: str
    check_out: str
    nights: int
    adults: int
    children: int
    meal_quantity: int | None = Field(default=None, strict=True, ge=0, le=10000)
    coupon_code: str = Field(default="", max_length=80)
    meal_plan_id: str
    meal_plan_code: str
    total_room_cost: float
    total_meal_cost: float
    grand_total: float
    status: str
    booking_source: str | None
    special_requests: str | None
    early_check_in: bool
    late_check_out: bool
    primary_aadhar_no: str | None
    primary_aadhar_file_url: str | None
    co_guests: list[dict] | None
    customer_id: str | None
    created_at: str
    updated_at: str


class BaseQuoteRequest(BaseModel):
    booking_source_id: str | None = Field(default=None, max_length=100)
    meal_quantity: int | None = Field(default=None, strict=True, ge=0, le=10000)
    coupon_code: str = Field(default="", max_length=80)
    meal_plan_id: str = Field(default='',max_length=100)
    adults: int = Field(default=1,ge=1,le=100)
    children: int = Field(default=0,ge=0,le=100)
    room_type_id: str
    room_number: str = ""
    check_in: str
    check_out: str
    arrival_time: str | None = None
    nightly_rate_override: Decimal | None = Field(default=None, gt=0, le=10000000, max_digits=14, decimal_places=2)
    manual_adjustment: float = 0
    manual_adjustment_reason: str = ""
    quote_source: Literal["room_type", "room_rate"] = "room_type"
