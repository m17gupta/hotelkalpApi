from datetime import datetime
from typing import Optional
from pydantic import Field
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelMaintenance(KalpHotelTimestampDocument):
    revision: int = 0
    task_history: list[dict] = Field(alias="taskHistory", default_factory=list)
    room_number: int | str = Field(alias="roomNumber", default="")
    room_type_id: Optional[str] = Field(alias="roomTypeId", default=None)
    issue: str = ""
    priority: str = "medium"
    status: str = "open"
    reported_by: Optional[str] = Field(alias="reportedBy", default=None)
    assigned_to: Optional[str] = Field(alias="assignedTo", default=None)
    assigned_user_id: Optional[str] = Field(alias="assignedUserId", default=None)
    assigned_user_name: Optional[str] = Field(alias="assignedUserName", default=None)
    notes: Optional[str] = None
    reported_at: Optional[datetime] = Field(alias="reportedAt", default=None)

    class Settings:
        name = "kalp_hotel_maintenance"
