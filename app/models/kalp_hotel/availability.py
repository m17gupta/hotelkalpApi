from typing import Optional
from pydantic import Field
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelAvailability(KalpHotelTimestampDocument):
    room_id: Optional[str] = Field(alias="roomId", default=None)
    date: str = ""
    is_available: bool = Field(alias="isAvailable", default=True)

    class Settings:
        name = "kalp_hotel_availability"
