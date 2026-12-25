from typing import Optional
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelPricing(KalpHotelTimestampDocument):
    room_id: Optional[str] = None
    base_price: Optional[int] = None
    seasonal_pricing: Optional[list[dict]] = None

    class Settings:
        name = "kalp_hotel_pricing"
