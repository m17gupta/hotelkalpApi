from pydantic import BaseModel


class CreateTestimonialRequest(BaseModel):
    name: str = ""
    location: str | None = None
    text: str | None = None
    rating: int | None = None
    is_active: bool = True
    stay_date: str | None = None


class UpdateTestimonialRequest(BaseModel):
    id: str
    name: str | None = None
    location: str | None = None
    text: str | None = None
    rating: int | None = None
    is_active: bool | None = None
    stay_date: str | None = None


class TestimonialResponse(BaseModel):
    id: str
    name: str
    location: str | None
    text: str | None
    rating: int | None
    is_active: bool
    stay_date: str | None
    created_at: str
    updated_at: str
