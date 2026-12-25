"""Pydantic schemas for Travel agency-owned Hotels, Room Types, Transport, Tickets, Activities & Settings."""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


MealPlanCode = Literal["EP", "CP", "MAP", "AP"]
RoomBedType = Literal["King", "Queen", "Twin", "Single", "Suite", "Bunk", "Custom"]
PropertyCategory = Literal["hotel", "resort", "boutique", "homestay", "villa", "camp", "guesthouse"]
TransportMode = Literal[
    "cab",
    "sedan",
    "suv",
    "tempo_traveller",
    "coach",
    "airport_transfer",
    "railway_transfer",
    "ferry",
    "self_drive",
    "custom",
]
PricingUnit = Literal["per_trip", "per_day", "per_km", "per_hour"]
TicketType = Literal["flight", "train", "bus", "ferry", "attraction", "event_pass"]
TicketStatus = Literal["active", "sold_out", "cancelled", "archived"]


class HotelRoomTypeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str | None = Field(default=None, max_length=80)
    name: str = Field(min_length=1, max_length=120)
    bed_type: RoomBedType = "King"
    max_adults: int = Field(default=2, ge=1, le=20)
    max_children: int = Field(default=1, ge=0, le=20)
    inventory_count: int = Field(default=1, ge=0, le=2000)
    meal_plan: MealPlanCode = "CP"
    base_rate_minor: int = Field(default=0, ge=0)
    weekend_rate_minor: int | None = Field(default=None, ge=0)
    extra_adult_rate_minor: int | None = Field(default=None, ge=0)
    extra_child_rate_minor: int | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    amenities: list[str] = Field(default_factory=list, max_length=50)
    enabled: bool = True


class HotelRoomTypeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    bed_type: RoomBedType | None = None
    max_adults: int | None = Field(default=None, ge=1, le=20)
    max_children: int | None = Field(default=None, ge=0, le=20)
    inventory_count: int | None = Field(default=None, ge=0, le=2000)
    meal_plan: MealPlanCode | None = None
    base_rate_minor: int | None = Field(default=None, ge=0)
    weekend_rate_minor: int | None = Field(default=None, ge=0)
    extra_adult_rate_minor: int | None = Field(default=None, ge=0)
    extra_child_rate_minor: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    amenities: list[str] | None = Field(default=None, max_length=50)
    enabled: bool | None = None


class TravelHotelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=180)
    city: str = Field(default="", max_length=120)
    country: str = Field(default="", max_length=120)
    location_id: str | None = Field(default=None, max_length=120)
    address: str = Field(default="", max_length=400)
    star_rating: str = Field(default="4", max_length=30)
    property_category: PropertyCategory = "hotel"
    check_in_time: str = Field(default="14:00", max_length=20)
    check_out_time: str = Field(default="11:00", max_length=20)
    amenities: list[str] = Field(default_factory=list, max_length=100)
    meal_plans_offered: list[MealPlanCode] = Field(default_factory=lambda: ["EP", "CP"])
    contact_phone: str = Field(default="", max_length=40)
    contact_email: str = Field(default="", max_length=180)
    cancellation_policy: str = Field(default="", max_length=2000)
    description: str = Field(default="", max_length=5000)
    images: list[str] = Field(default_factory=list, max_length=50)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    room_types: list[HotelRoomTypeInput] = Field(default_factory=list, max_length=50)
    enabled: bool = True


class TravelHotelUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=2, max_length=180)
    city: str | None = Field(default=None, max_length=120)
    country: str | None = Field(default=None, max_length=120)
    location_id: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, max_length=400)
    star_rating: str | None = Field(default=None, max_length=30)
    property_category: PropertyCategory | None = None
    check_in_time: str | None = Field(default=None, max_length=20)
    check_out_time: str | None = Field(default=None, max_length=20)
    amenities: list[str] | None = Field(default=None, max_length=100)
    meal_plans_offered: list[MealPlanCode] | None = None
    contact_phone: str | None = Field(default=None, max_length=40)
    contact_email: str | None = Field(default=None, max_length=180)
    cancellation_policy: str | None = Field(default=None, max_length=2000)
    description: str | None = Field(default=None, max_length=5000)
    images: list[str] | None = Field(default=None, max_length=50)
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    room_types: list[HotelRoomTypeInput] | None = Field(default=None, max_length=50)
    enabled: bool | None = None


class TravelTransportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=180)
    service_mode: TransportMode = "cab"
    vehicle_category: str = Field(default="", max_length=80)
    pickup_location: str = Field(default="", max_length=180)
    drop_location: str = Field(default="", max_length=180)
    location_id: str | None = Field(default=None, max_length=120)
    seating_capacity: int = Field(default=4, ge=1, le=100)
    luggage_capacity: int = Field(default=3, ge=0, le=100)
    ac: bool = True
    driver_included: bool = True
    pricing_unit: PricingUnit = "per_trip"
    base_rate_minor: int = Field(default=0, ge=0)
    extra_km_rate_minor: int | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    vendor_name: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=2000)
    images: list[str] = Field(default_factory=list, max_length=25)
    enabled: bool = True


class TravelTransportUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=2, max_length=180)
    service_mode: TransportMode | None = None
    vehicle_category: str | None = Field(default=None, max_length=80)
    pickup_location: str | None = Field(default=None, max_length=180)
    drop_location: str | None = Field(default=None, max_length=180)
    location_id: str | None = Field(default=None, max_length=120)
    seating_capacity: int | None = Field(default=None, ge=1, le=100)
    luggage_capacity: int | None = Field(default=None, ge=0, le=100)
    ac: bool | None = None
    driver_included: bool | None = None
    pricing_unit: PricingUnit | None = None
    base_rate_minor: int | None = Field(default=None, ge=0)
    extra_km_rate_minor: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    vendor_name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    images: list[str] | None = Field(default=None, max_length=25)
    enabled: bool | None = None


class TravelTicketCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=2, max_length=180)
    ticket_type: TicketType = "flight"
    carrier: str = Field(default="", max_length=120)
    route_code: str = Field(default="", max_length=60)
    origin: str = Field(default="", max_length=120)
    destination: str = Field(default="", max_length=120)
    location_id: str | None = Field(default=None, max_length=120)
    departure_time: str = Field(default="", max_length=64)
    arrival_time: str = Field(default="", max_length=64)
    travel_class: str = Field(default="economy", max_length=60)
    fare_minor: int = Field(default=0, ge=0)
    markup_minor: int = Field(default=0, ge=0)
    selling_price_minor: int | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    seats_allotted: int = Field(default=10, ge=0, le=2000)
    seats_available: int | None = Field(default=None, ge=0, le=2000)
    refundable: bool = True
    pnr_reference: str = Field(default="", max_length=80)
    baggage_allowance: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=2000)
    status: TicketStatus = "active"
    enabled: bool = True

    @model_validator(mode="after")
    def sync_counts_and_price(self):
        if self.seats_available is None:
            self.seats_available = self.seats_allotted
        if self.seats_available > self.seats_allotted:
            raise ValueError("seats_available cannot exceed seats_allotted.")
        if self.selling_price_minor is None:
            self.selling_price_minor = self.fare_minor + self.markup_minor
        return self


class TravelTicketUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str | None = Field(default=None, min_length=2, max_length=180)
    ticket_type: TicketType | None = None
    carrier: str | None = Field(default=None, max_length=120)
    route_code: str | None = Field(default=None, max_length=60)
    origin: str | None = Field(default=None, max_length=120)
    destination: str | None = Field(default=None, max_length=120)
    location_id: str | None = Field(default=None, max_length=120)
    departure_time: str | None = Field(default=None, max_length=64)
    arrival_time: str | None = Field(default=None, max_length=64)
    travel_class: str | None = Field(default=None, max_length=60)
    fare_minor: int | None = Field(default=None, ge=0)
    markup_minor: int | None = Field(default=None, ge=0)
    selling_price_minor: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    seats_allotted: int | None = Field(default=None, ge=0, le=2000)
    seats_available: int | None = Field(default=None, ge=0, le=2000)
    refundable: bool | None = None
    pnr_reference: str | None = Field(default=None, max_length=80)
    baggage_allowance: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)
    status: TicketStatus | None = None
    enabled: bool | None = None


class TravelActivityCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=180)
    location: str = Field(default="", max_length=120)
    location_id: str | None = Field(default=None, max_length=120)
    kind: str = Field(default="sightseeing", max_length=60)
    default_duration: str = Field(default="2 hours", max_length=80)
    default_start_time: str = Field(default="09:00", max_length=30)
    default_end_time: str = Field(default="11:00", max_length=30)
    price_minor: int = Field(default=0, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    highlights: list[str] = Field(default_factory=list, max_length=50)
    description: str = Field(default="", max_length=3000)
    images: list[str] = Field(default_factory=list, max_length=30)
    enabled: bool = True


class TravelActivityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=2, max_length=180)
    location: str | None = Field(default=None, max_length=120)
    location_id: str | None = Field(default=None, max_length=120)
    kind: str | None = Field(default=None, max_length=60)
    default_duration: str | None = Field(default=None, max_length=80)
    default_start_time: str | None = Field(default=None, max_length=30)
    default_end_time: str | None = Field(default=None, max_length=30)
    price_minor: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    highlights: list[str] | None = Field(default=None, max_length=50)
    description: str | None = Field(default=None, max_length=3000)
    images: list[str] | None = Field(default=None, max_length=30)
    enabled: bool | None = None


class TravelSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    default_currency: str = Field(default="INR", min_length=3, max_length=8)
    default_markup_percent: float = Field(default=10.0, ge=0, le=500)
    default_meal_plan: MealPlanCode = "CP"
    default_child_policy: str = Field(default="Children under 5 stay free without extra bed.", max_length=1000)
    default_cancellation_policy: str = Field(default="Free cancellation up to 15 days before departure.", max_length=2000)
    default_inclusions: list[str] = Field(default_factory=list, max_length=50)
    default_exclusions: list[str] = Field(default_factory=list, max_length=50)
    enabled_services: dict[str, bool] = Field(default_factory=dict)
    custom_titles: dict[str, str] = Field(default_factory=dict)
    expected_version: int | None = Field(default=None, ge=1)
