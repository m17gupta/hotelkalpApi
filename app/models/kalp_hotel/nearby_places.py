from typing import Optional
from app.models.kalp_hotel.base import KalpHotelTimestampDocument
from pydantic import Field


class KalpHotelNearbyPlace(KalpHotelTimestampDocument):
    name: str
    category: str = 'other'
    google_maps_url: str = Field(default='', alias='googleMapsUrl')
    description: Optional[str] = None
    distance: Optional[str] = None
    image: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None

    class Settings:
        name = "kalp_hotel_nearby_places"
