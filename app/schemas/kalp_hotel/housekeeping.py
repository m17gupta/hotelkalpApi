from typing import Optional
from pydantic import Field, field_validator
from app.schemas.kalp_hotel.request_base import HotelRequest as BaseModel


class HousekeepingTaskFields(BaseModel):
    status: str | None = None
    priority: str | None = None
    assigned_user_id: str | None = Field(default=None, max_length=36)
    assigned_to: str | None = Field(default=None, max_length=160)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator('status', 'priority')
    @classmethod
    def valid_task_value(cls, value, info):
        if value is None:
            return value
        normalized = value.strip().lower().replace(' ', '_').replace('-', '_')
        allowed = {'pending', 'in_progress', 'cleaned', 'inspected'} if info.field_name == 'status' else {'normal', 'low', 'medium', 'high', 'urgent'}
        if normalized not in allowed:
            raise ValueError('Unsupported housekeeping ' + info.field_name)
        return normalized


class CreateHousekeepingRequest(HousekeepingTaskFields):
    track_changes: bool = False
    status: str = 'pending'
    priority: str = 'normal'
    notes: str = Field(default='', max_length=2000)
    room_number: str
    room_type_id: Optional[str] = None
    room_type_name: Optional[str] = None
    floor: Optional[int] = None


class UpdateHousekeepingRequest(HousekeepingTaskFields):
    expected_revision: int | None = Field(default=None, ge=0)
    id: str
    room_number: str | None = None
    room_type_id: str | None = None
    room_type_name: str | None = None
    floor: int | None = None


class HousekeepingResponse(BaseModel):
    id: str
    room_number: str
    room_type_id: str | None
    room_type_name: str | None
    floor: int | None
    created_at: str
    updated_at: str
