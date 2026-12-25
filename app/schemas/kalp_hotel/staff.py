from typing import Optional
from app.schemas.kalp_hotel.request_base import HotelRequest as BaseModel


class CreateStaffRequest(BaseModel):
    employee_id: str
    first_name: str
    last_name: str
    role: str
    department: str
    shift: str
    phone: str
    email: str
    emergency_contact: Optional[str] = None
    join_date: Optional[str] = None
    status: str = "active"
    notes: Optional[str] = None


class UpdateStaffRequest(BaseModel):
    id: str
    employee_id: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    role: str | None = None
    department: str | None = None
    shift: str | None = None
    phone: str | None = None
    email: str | None = None
    emergency_contact: str | None = None
    join_date: str | None = None
    status: str | None = None
    notes: str | None = None


class StaffResponse(BaseModel):
    id: str
    employee_id: str
    first_name: str
    last_name: str
    role: str
    department: str
    shift: str
    phone: str
    email: str
    emergency_contact: str | None
    join_date: str | None
    status: str
    notes: str | None
    created_at: str
    updated_at: str
