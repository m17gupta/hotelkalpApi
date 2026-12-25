from datetime import datetime
from typing import Optional
from pydantic import Field, field_validator
from app.schemas.kalp_hotel.request_base import HotelRequest as BaseModel


class MaintenanceTaskFields(BaseModel):
    priority: str | None = None
    status: str | None = None
    assigned_user_id: str | None = Field(default=None, max_length=36)
    assigned_to: str | None = Field(default=None, max_length=160)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator('status', 'priority')
    @classmethod
    def valid_task_value(cls, value, info):
        if value is None:
            return value
        normalized = value.strip().lower().replace(' ', '_').replace('-', '_')
        allowed = {'open', 'in_progress', 'resolved', 'deferred'} if info.field_name == 'status' else {'critical', 'high', 'medium', 'low'}
        if normalized not in allowed:
            raise ValueError('Unsupported maintenance ' + info.field_name)
        return normalized


class CreateMaintenanceRequest(MaintenanceTaskFields):
    track_changes: bool = False
    room_number: str
    room_type_id: Optional[str] = None
    issue: str
    priority: str = "medium"
    status: str = "open"
    reported_by: Optional[str] = None
    reported_at: Optional[datetime] = None


class UpdateMaintenanceRequest(MaintenanceTaskFields):
    expected_revision: int | None = Field(default=None, ge=0)
    id: str
    room_number: str | None = None
    room_type_id: str | None = None
    issue: str | None = None
    reported_by: str | None = None
    reported_at: datetime | None = None


class MaintenanceResponse(BaseModel):
    id: str
    room_number: str
    room_type_id: str | None
    issue: str
    priority: str
    status: str
    reported_by: str | None
    assigned_to: str | None
    notes: str | None
    reported_at: str | None
    created_at: str
    updated_at: str
