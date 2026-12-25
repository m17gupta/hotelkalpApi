from typing import Optional
from pydantic import BaseModel


class CreatePricingRequest(BaseModel):
    room_id: Optional[str] = None
    base_price: Optional[int] = None
    seasonal_pricing: Optional[list[dict]] = None


class UpdatePricingRequest(BaseModel):
    id: str | None = None
    room_id: str | None = None
    base_price: int | None = None
    seasonal_pricing: list[dict] | None = None


class PricingResponse(BaseModel):
    id: str
    room_id: str | None
    base_price: int | None
    seasonal_pricing: list[dict] | None
    created_at: str
    updated_at: str
