from typing import Optional
from pydantic import BaseModel


class CreateCustomerRequest(BaseModel):
    first_name: str
    last_name: str
    email: str
    phone: str
    nationality: Optional[str] = None
    aadhar_no: Optional[str] = None
    dob: Optional[str] = None
    loyalty_tier: Optional[str] = None
    vip: bool = False
    preferred_room: Optional[str] = None
    dietary_pref: Optional[str] = None
    address: Optional[str] = None
    company: Optional[str] = None
    notes: Optional[str] = None


class UpdateCustomerRequest(BaseModel):
    id: str
    first_name: str | None = None
    last_name: str | None = None
    email: str | None = None
    phone: str | None = None
    nationality: str | None = None
    aadhar_no: str | None = None
    dob: str | None = None
    loyalty_tier: str | None = None
    vip: bool | None = None
    preferred_room: str | None = None
    dietary_pref: str | None = None
    address: str | None = None
    company: str | None = None
    notes: str | None = None


class CustomerResponse(BaseModel):
    id: str
    first_name: str
    last_name: str
    email: str
    phone: str
    nationality: str | None
    aadhar_no: str | None
    dob: str | None
    loyalty_tier: str | None
    vip: bool
    preferred_room: str | None
    dietary_pref: str | None
    address: str | None
    company: str | None
    notes: str | None
    created_at: str
    updated_at: str
