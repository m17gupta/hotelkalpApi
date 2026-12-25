from typing import Optional, Literal
from pydantic import Field
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelPricingRule(KalpHotelTimestampDocument):
    revision: int = 0
    application_mode: Literal['reference','automatic'] | None = Field(default=None, alias='applicationMode')
    room_type_id: str = Field(alias="roomTypeId", default="")
    type: str = ""
    label: str = ""
    threshold: int = 0
    unit: str = ""
    discount: float = 0.0
    enabled: bool = True
    adjustment_mode: Literal["fixed_rate", "amount", "percent"] = Field(default="percent", alias="adjustmentMode")
    adjustment_value: float = Field(default=0, alias="adjustmentValue")
    start_date: str | None = Field(default=None, alias="startDate")
    end_date: str | None = Field(default=None, alias="endDate")
    weekdays: list[int] = Field(default_factory=list)
    priority: int = 0
    minimum_occupancy: int = Field(default=1, alias="minimumOccupancy")
    maximum_occupancy: int | None = Field(default=None, alias="maximumOccupancy")
    extra_person_price: float | None = Field(default=None, alias="extraPersonPrice", ge=0)

    class Settings:
        name = "kalp_hotel_pricing_rules"
