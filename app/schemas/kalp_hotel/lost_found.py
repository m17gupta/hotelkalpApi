from typing import Optional
from pydantic import BaseModel


class CreateLostFoundRequest(BaseModel):
    item_name: str
    description: Optional[str] = None
    found_by: Optional[str] = None
    found_date: Optional[str] = None
    location: Optional[str] = None
    status: str = "unclaimed"
    claimed_by: Optional[str] = None


class UpdateLostFoundRequest(BaseModel):
    id: str
    item_name: str | None = None
    description: str | None = None
    found_by: str | None = None
    found_date: str | None = None
    location: str | None = None
    status: str | None = None
    claimed_by: str | None = None


class LostFoundResponse(BaseModel):
    id: str
    item_name: str
    description: str | None
    found_by: str | None
    found_date: str | None
    location: str | None
    status: str
    claimed_by: str | None
    created_at: str
    updated_at: str
