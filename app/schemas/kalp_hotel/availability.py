from typing import Optional
from pydantic import BaseModel


class CreateAvailabilityRequest(BaseModel):
    room_id: str | None = None
    date: str
    is_available: bool = True


class UpdateAvailabilityRequest(BaseModel):
    id: str | None = None
    room_id: str | None = None
    date: str | None = None
    is_available: bool | None = None


class AvailabilityResponse(BaseModel):
    id: str
    room_id: str | None
    date: str
    is_available: bool
    created_at: str
    updated_at: str
