from pydantic import Field, field_validator
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelSettings(KalpHotelTimestampDocument):
    map_link: str = Field(default='', alias='mapLink')
    room_amenity_ids: list[str] = Field(default_factory=list,alias='roomAmenityIds')
    room_amenities_revision: int = Field(default=0,alias='roomAmenitiesRevision')
    amenity_ids: list[str] = Field(default_factory=list,alias='amenityIds')
    amenities_revision: int = Field(default=0,alias='amenitiesRevision')
    use_floors: bool = Field(default=False, alias="useFloors")
    cancellation_policy: str = Field(default="", alias="cancellationPolicy")
    child_policy: str = Field(default="", alias="childPolicy")
    pet_policy: str = Field(default="", alias="petPolicy")
    timezone: str = ""
    latitude: str = ""
    longitude: str = ""
    legal_name: str = Field(default="", alias="legalName")
    name: str = Field(default="")
    short_description: str = Field(default="", alias="shortDescription")
    address: str = Field(default="")
    contact_number: str = Field(default="", alias="contactNumber")
    email: str = Field(default="")
    check_in_time: str = Field(default="14:00", alias="checkInTime")
    check_out_time: str = Field(default="11:00", alias="checkOutTime")
    star_rating: int = Field(default=3, alias="starRating")
    logo_url: str = Field(default="", alias="logoUrl")
    logo_assets: dict | None = Field(default=None, alias='logoAssets')
    city: str = Field(default="")
    country: str = Field(default="")
    website: str = Field(default="")
    phone: str = Field(default="")

    @field_validator("phone", "contact_number", mode="before")
    @classmethod
    def coerce_to_str(cls, v):
        """MongoDB stores these as $numberLong (Int64); coerce to string."""
        if v is None:
            return ""
        return str(v)

    class Settings:
        name = "kalp_hotel_settings"
