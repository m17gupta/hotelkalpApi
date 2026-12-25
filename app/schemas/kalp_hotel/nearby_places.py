from typing import Optional, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.core.google_maps_url import google_maps_url

PlaceCategory = Literal['transport','hospital','education','shopping','attraction','park','venue','residential_area','other']


class PlaceFields(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    @field_validator('google_maps_url', check_fields=False)
    @classmethod
    def valid_map(cls, value):
        return google_maps_url(value)

    @field_validator('name', check_fields=False)
    @classmethod
    def valid_name(cls, value):
        if value is not None and not value.strip():
            raise ValueError('Enter a place name.')
        return value.strip() if value is not None else value


class CreateNearbyPlaceRequest(PlaceFields):
    name: str = Field(min_length=1, max_length=160)
    category: PlaceCategory = 'other'
    google_maps_url: str = Field(default='', alias='googleMapsUrl', max_length=2000)
    description: Optional[str] = None
    distance: Optional[str] = Field(default=None, max_length=80)
    image: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None


class UpdateNearbyPlaceRequest(PlaceFields):
    id: str
    name: str | None = Field(default=None, min_length=1, max_length=160)
    category: PlaceCategory | None = None
    google_maps_url: str | None = Field(default=None, alias='googleMapsUrl', max_length=2000)
    description: str | None = None
    distance: str | None = Field(default=None, max_length=80)
    image: str | None = None
    lat: float | None = None
    lng: float | None = None


class NearbyPlaceResponse(BaseModel):
    id: str
    name: str
    category: PlaceCategory = 'other'
    googleMapsUrl: str = ''
    description: str | None
    distance: str | None
    image: str | None
    lat: float | None
    lng: float | None
    created_at: str
    updated_at: str


class NearbyPlaceOrderRequest(BaseModel):
    ids: list[str] = Field(max_length=1000)
    expectedRevision: int = Field(ge=0)
