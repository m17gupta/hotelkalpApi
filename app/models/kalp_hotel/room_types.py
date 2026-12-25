from pydantic import Field
from app.schemas.kalp_hotel.room_attributes import RoomSize, RoomAttribute
from app.models.kalp_hotel.base import KalpHotelTimestampDocument

class KalpHotelRoomType(KalpHotelTimestampDocument):
    default_occupancy: int | None = Field(default=None, alias="defaultOccupancy", ge=1, le=100)
    name: str = Field(alias="roomName", default="")
    slug: str = ""
    room_category: str = Field(alias="roomCategory", default="")
    bed_type: str = Field(alias="bedType", default="")
    max_occupancy: int = Field(alias="maxOccupancy", default=1)
    room_size: int | str = Field(alias="roomSize", default="")
    view: str = ""
    smoking_policy: str = Field(alias="smokingPolicy", default="non-smoking")
    balcony_available: bool = Field(alias="balconyAvailable", default=False)
    room_theme: str = Field(alias="roomTheme", default="")
    soundproofing_level: str = Field(alias="soundproofingLevel", default="")
    in_room_workspace: bool = Field(alias="inRoomWorkspace", default=False)
    entertainment_options: str = Field(alias="entertainmentOptions", default="")
    bathroom_type: str = Field(alias="bathroomType", default="")
    floor_preference: str = Field(alias="floorPreference", default="")
    base_price: float = Field(alias="basePrice", default=0.0)
    extra_bed_price: float = Field(alias="extraBedPrice", default=0.0)
    extra_person_price: float = Field(alias="extraPersonPrice",default=0.0,ge=0,allow_inf_nan=False)
    refundable: bool = True
    currency: str = "INR"
    amenity_ids: list[str] = Field(alias="amenityIds", default=[])
    images: list[str] = []
    room_numbers: list[str] = Field(alias="roomNumbers", default=[])
    is_test: bool = Field(alias="isTest", default=False)

    size: RoomSize | None = None
    attributes: list[RoomAttribute] = Field(default_factory=list)

    class Settings:
        name = "kalp_hotel_room_types"
