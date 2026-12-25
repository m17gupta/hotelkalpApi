from typing import Optional
from pydantic import BaseModel


class CreateAmenityRequest(BaseModel):
    name: str
    facilities: Optional[list[dict]] = None


class UpdateAmenityRequest(BaseModel):
    id: str
    name: str | None = None
    facilities: list[dict] | None = None


class AmenityResponse(BaseModel):
    id: str
    name: str
    facilities: list[dict] | None
    created_at: str
    updated_at: str
