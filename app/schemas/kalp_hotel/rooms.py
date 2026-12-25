from pydantic import Field
from app.schemas.kalp_hotel.room_attributes import RoomSize, RoomAttribute
from datetime import datetime
from typing import Literal
from app.schemas.kalp_hotel.request_base import HotelRequest as BaseModel

class CreateRoomRequest(BaseModel):
    readiness: Literal['Ready','Cleaning','Maintenance','Unconfirmed'] = 'Unconfirmed'
    max_occupancy_override: int | None = Field(default=None, ge=1, le=100)
    size_override: RoomSize | None = None
    attribute_overrides: dict[str, str | float | bool] = Field(default_factory=dict)
    room_number: str
    room_type_id: str
    room_type_name: str = ""
    floor_id: str | None = Field(default=None, max_length=100)
    floor: str = ""
    status: str = "available"
    is_active: bool = True
    features: list[str] = []
    amenity_ids: list[str] = Field(default_factory=list, alias="amenityIds")
    notes: str = ""
    last_cleaned: datetime | None = None

class UpdateRoomRequest(BaseModel):
    readiness: Literal['Ready','Cleaning','Maintenance','Unconfirmed'] | None = None
    max_occupancy_override: int | None = Field(default=None, ge=1, le=100)
    size_override: RoomSize | None = None
    attribute_overrides: dict[str, str | float | bool] = Field(default_factory=dict)
    id: str
    room_number: str | None = None
    room_type_id: str | None = None
    room_type_name: str | None = None
    floor_id: str | None = Field(default=None, max_length=100)
    floor: str | None = None
    status: str | None = None
    is_active: bool | None = None
    features: list[str] | None = None
    amenity_ids: list[str] | None = Field(default=None, alias="amenityIds")
    notes: str | None = None
    last_cleaned: datetime | None = None

class RoomResponse(BaseModel):
    readiness: Literal['Ready','Cleaning','Maintenance','Unconfirmed'] = 'Unconfirmed'
    max_occupancy_override: int | None = Field(default=None, ge=1, le=100)
    size_override: RoomSize | None = None
    attribute_overrides: dict[str, str | float | bool] = Field(default_factory=dict)
    id: str
    room_number: str
    room_type_id: str
    room_type_name: str
    floor_id: str | None = Field(default=None, max_length=100)
    floor: str
    status: str
    is_active: bool
    features: list[str]
    amenity_ids: list[str] = Field(default_factory=list, alias="amenityIds")
    notes: str
    last_cleaned: str | None
    created_at: str
    updated_at: str
