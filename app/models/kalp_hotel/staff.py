from typing import Optional
from pydantic import Field
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelStaff(KalpHotelTimestampDocument):
    employee_id: str = Field(alias="employeeId")
    first_name: str = Field(alias="firstName")
    last_name: str = Field(alias="lastName")
    role: str
    department: str
    shift: str
    phone: str
    email: str
    emergency_contact: Optional[str] = Field(alias="emergencyContact", default=None)
    join_date: Optional[str] = Field(alias="joinDate", default=None)
    status: str = "active"
    today_attendance: Optional[str] = Field(alias="todayAttendance", default=None)
    notes: Optional[str] = None

    class Settings:
        name = "kalp_hotel_staff"
