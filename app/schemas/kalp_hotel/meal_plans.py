from pydantic import BaseModel, Field


class CreateMealPlanRequest(BaseModel):
    active: bool = True
    code: str = ""
    name: str = ""
    description: str = ""
    price_per_person_per_night: int = Field(default=0, ge=0, le=10000000)


class UpdateMealPlanRequest(BaseModel):
    active: bool | None = None
    id: str
    code: str | None = None
    name: str | None = None
    description: str | None = None
    price_per_person_per_night: int | None = Field(default=None, ge=0, le=10000000)


class MealPlanResponse(BaseModel):
    id: str
    code: str
    name: str
    description: str
    price_per_person_per_night: int
    created_at: str
    updated_at: str
