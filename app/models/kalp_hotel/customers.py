from datetime import datetime
from typing import Optional

from pydantic import Field, field_validator
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelCustomer(KalpHotelTimestampDocument):
    first_name: str = Field(alias="firstName", default="")
    last_name: str = Field(alias="lastName", default="")
    email: str = ""
    phone: str = ""
    nationality: Optional[str] = None
    aadhar_no: Optional[str] = Field(alias="aadharNo", default=None)

    dob: Optional[str] = None
    loyalty_tier: Optional[str] = Field(alias="loyaltyTier", default=None)
    vip: bool = False
    preferred_room: Optional[str] = Field(alias="preferredRoom", default=None)
    dietary_pref: Optional[str] = Field(alias="dietaryPref", default=None)
    address: Optional[str] = None
    company: Optional[str] = None
    notes: Optional[str] = None

    @field_validator("phone", "aadhar_no", "dob", mode="before")
    @classmethod
    def coerce_to_str(cls, v):
        if isinstance(v, (int, float)):
            return str(v)
        if isinstance(v, datetime):
            return v.isoformat()
        return v

    class Settings:
        name = "kalp_hotel_customers"
