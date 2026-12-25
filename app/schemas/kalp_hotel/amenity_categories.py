from pydantic import BaseModel


class CreateAmenityCategoryRequest(BaseModel):
    name: str


class AmenityCategoryResponse(BaseModel):
    id: str
    name: str
    created_at: str
    updated_at: str


class UpdateAmenityCategoryRequest(BaseModel):
    id: str
    name: str | None = None
