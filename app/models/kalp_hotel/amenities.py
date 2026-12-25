from typing import Optional
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelAmenity(KalpHotelTimestampDocument):
    name: str
    facilities: Optional[list[dict]] = None

    class Settings:
        name = "kalp_hotel_amenities"
