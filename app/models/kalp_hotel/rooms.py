from datetime import datetime
from typing import Optional
from pydantic import Field
from app.schemas.kalp_hotel.room_attributes import RoomSize, RoomAttribute
from app.models.kalp_hotel.base import KalpHotelTimestampDocument

class KalpHotelRoom(KalpHotelTimestampDocument):
    readiness: str = "Unconfirmed"
    room_number: int | str = Field(alias="roomNumber", default="")
    room_type_id: str = Field(alias="roomTypeId", default="")
    room_type_name: str = Field(alias="roomTypeName", default="")
    floor_id: str | None = Field(default=None, alias="floorId")
    floor: int | str = Field(default="")
    status: str = "available"
    is_active: bool = Field(alias="isActive", default=True)
    features: list[str] = []
    amenity_ids: list[str] = Field(default_factory=list, alias="amenityIds")
    notes: str = ""
    last_cleaned: Optional[datetime] = Field(alias="lastCleaned", default=None)

    max_occupancy_override: int | None = Field(default=None, alias="maxOccupancyOverride", ge=1, le=100)
    size_override: RoomSize | None = Field(default=None, alias="sizeOverride")
    attribute_overrides: dict[str, str | float | bool] = Field(default_factory=dict, alias="attributeOverrides")

    class Settings:
        name = "kalp_hotel_rooms"
