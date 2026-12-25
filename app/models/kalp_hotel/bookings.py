from datetime import datetime
from typing import Optional

from pydantic import Field, field_validator, model_validator
from app.models.kalp_hotel.base import KalpHotelTimestampDocument
from app.schemas.kalp_hotel.visit_purpose import VisitPurpose


class KalpHotelBooking(KalpHotelTimestampDocument):
    visit_purpose: VisitPurpose | None = Field(default=None, alias='visitPurpose', exclude_if=lambda value: value is None)
    is_enquiry: bool = Field(default=False, alias='isEnquiry')
    enquiry_mode: str = Field(default='single', alias='enquiryMode')
    enquiry_room_count: int = Field(default=1, alias='enquiryRoomCount')
    enquiry_room_preferences: list[dict] = Field(default_factory=list, alias='enquiryRoomPreferences')
    enquiry_room_type_preferences: list[dict] = Field(default_factory=list, alias='enquiryRoomTypePreferences')
    enquiry_sharing_preferences: list[int] = Field(default_factory=list, alias='enquirySharingPreferences')
    enquiry_group_id: str | None = Field(default=None, alias='enquiryGroupId')
    enquiry_origin: str | None = Field(default=None, alias='enquiryOrigin')
    enquiry_converted_at: str | None = Field(default=None, alias='enquiryConvertedAt')
    registration_managed: bool = Field(default=False, alias="registrationManaged")
    registration_pending: bool = Field(default=False, alias="registrationPending")
    customer_cancellation: dict | None = Field(default=None, alias='customerCancellation')
    group_id: str | None = Field(default=None, alias="groupId")
    allocation_key: str | None = Field(default=None, alias="allocationKey")
    booking_ref: str = Field(alias="bookingRef", default="")
    pin: Optional[str] = Field(alias="pin", default=None)
    base_quote: dict | None = Field(default=None, alias="baseQuote")
    nightly_rate_override: float | None = Field(default=None, alias="nightlyRateOverride", gt=0, le=10000000)
    arrival_time: str | None = Field(default=None, alias="arrivalTime")
    departure_time: str | None = Field(default=None, alias="departureTime")
    booking_timezone: str | None = Field(default=None, alias="bookingTimezone")
    arrival_at: str | None = Field(default=None, alias="arrivalAt")
    departure_at: str | None = Field(default=None, alias="departureAt")
    currency: str = "INR"
    is_test: bool = Field(alias="isTest", default=False)
    check_in_actual: Optional[str] = Field(alias="checkInActual", default=None)
    check_out_actual: Optional[str] = Field(alias="checkOutActual", default=None)
    early_check_in_time: Optional[str] = Field(alias="earlyCheckInTime", default=None)
    late_check_out_time: Optional[str] = Field(alias="lateCheckOutTime", default=None)
    guest_name: str = Field(alias="guestName", default="")
    guest_email: str = Field(alias="guestEmail", default="")
    guest_phone: str = Field(alias="guestPhone", default="")
    room_type_id: str = Field(alias="roomTypeId", default="")
    room_type_name: str = Field(alias="roomTypeName", default="")
    room_number: Optional[int | str] = Field(alias="roomNumber", default=None)
    check_in: str = Field(alias="checkIn", default="")
    check_out: str = Field(alias="checkOut", default="")
    nights: int = 0
    adults: int = 1
    children: int = 0
    meal_quantity: int | None = Field(default=None, alias="mealQuantity", ge=0, le=10000)
    coupon_code: str = Field(default="", alias="couponCode")
    meal_plan_id: str = Field(alias="mealPlanId", default="")
    meal_plan_code: str = Field(alias="mealPlanCode", default="")
    total_room_cost: float = Field(alias="totalRoomCost", default=0.0)
    total_meal_cost: float = Field(alias="totalMealCost", default=0.0)
    subtotal_before_tax: float = Field(alias="subtotalBeforeTax", default=0.0)
    tax_rate: float = Field(alias="taxRate", default=0.0)
    tax_amount: float = Field(alias="taxAmount", default=0.0)
    prices_include_tax: bool = Field(alias="pricesIncludeTax", default=False)
    tax_breakdown: list[dict] = Field(alias="taxBreakdown", default_factory=list)
    grand_total: float = Field(alias="grandTotal", default=0.0)
    status: str = "pending"
    booking_source_id: str | None = Field(default=None, alias="bookingSourceId")
    booking_source_detail: str | None = Field(default=None, alias="bookingSourceDetail")
    booking_source: Optional[str] = Field(alias="bookingSource", default=None)
    special_requests: Optional[str] = Field(alias="specialRequests", default=None)
    early_check_in: bool = Field(alias="earlyCheckIn", default=False)
    late_check_out: bool = Field(alias="lateCheckOut", default=False)
    primary_aadhar_no: Optional[str] = Field(alias="primaryAadharNo", default=None)
    primary_aadhar_file_url: Optional[str] = Field(alias="primaryAadharFileUrl", default=None)
    co_guests: Optional[list[dict]] = Field(alias="coGuests", default=None)
    customer_id: Optional[str] = Field(alias="customerId", default=None)

    @field_validator("guest_phone", "primary_aadhar_no", mode="before")
    @classmethod
    def coerce_phone_to_str(cls, v):
        if isinstance(v, (int, float)):
            return str(v)
        return v

    @field_validator("check_in", "check_out", mode="before")
    @classmethod
    def coerce_datetime_to_str(cls, v):
        if isinstance(v, datetime):
            return v.isoformat()
        return v

    @model_validator(mode="after")
    def sync_booking_ref_and_pin(self):
        if not self.pin and self.booking_ref:
            self.pin = self.booking_ref
        elif not self.booking_ref and self.pin:
            self.booking_ref = self.pin
        return self

    class Settings:
        name = "kalp_hotel_bookings"
