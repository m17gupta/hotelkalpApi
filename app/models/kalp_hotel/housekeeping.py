from typing import Optional
from pydantic import Field
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelHousekeeping(KalpHotelTimestampDocument):
    revision: int = 0
    task_history: list[dict] = Field(alias="taskHistory", default_factory=list)
    status: str = "pending"
    priority: str = "normal"
    assigned_to: Optional[str] = Field(alias="assignedTo", default=None)
    assigned_user_id: Optional[str] = Field(alias="assignedUserId", default=None)
    assigned_user_name: Optional[str] = Field(alias="assignedUserName", default=None)
    notes: str = ""
    last_cleaned: Optional[str] = Field(alias="lastCleaned", default=None)
    room_number: int | str = Field(alias="roomNumber", default="")
    room_type_id: Optional[str] = Field(alias="roomTypeId", default=None)
    room_type_name: Optional[str] = Field(alias="roomTypeName", default=None)
    floor: Optional[int] = None

    class Settings:
        name = "kalp_hotel_housekeeping"
