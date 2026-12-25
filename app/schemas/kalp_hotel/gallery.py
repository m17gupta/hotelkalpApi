from pydantic import BaseModel


class CreateGalleryRequest(BaseModel):
    media_asset_id: str | None = None
    url: str = ""
    label: str | None = None
    order: int | None = None


class UpdateGalleryRequest(BaseModel):
    media_asset_id: str | None = None
    id: str
    url: str | None = None
    label: str | None = None
    order: int | None = None


class GalleryResponse(BaseModel):
    id: str
    url: str
    label: str | None
    order: int | None
    created_at: str
    updated_at: str
