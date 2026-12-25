from typing import Optional
from pydantic import Field
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelLostFound(KalpHotelTimestampDocument):
    item_name: str = Field(alias="itemName", default="")
    description: Optional[str] = None
    found_by: Optional[str] = Field(alias="foundBy", default=None)
    found_date: Optional[str] = Field(alias="foundDate", default=None)
    location: Optional[str] = None
    status: str = "unclaimed"
    claimed_by: Optional[str] = Field(alias="claimedBy", default=None)

    class Settings:
        name = "kalp_hotel_lost_found"
