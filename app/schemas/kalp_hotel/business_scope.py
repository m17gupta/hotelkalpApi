from typing import Literal, Any
from pydantic import BaseModel


class HotelBusinessCapabilities(BaseModel):
    roomAttributes: bool
    bootstrapVersion: Literal[2]
    scopeModel: Literal['hotel.business.v1']
    businessId: str
    propertySelectionRequired: Literal[False]
    bookingSourceCategories: bool


class HotelBusinessBootstrap(BaseModel):
    items: list[dict[str, Any]]
    total: int
    nextOffset: int | None
    tenantId: str
    businessId: str
    propertyId: None
    scopeModel: Literal['hotel.business.v1']
    observedAt: str
    bootstrapVersion: Literal[2]
