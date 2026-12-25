from pydantic import Field
from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelMealPlan(KalpHotelTimestampDocument):
    active: bool = True
    code: str = ""
    name: str = ""
    description: str = ""
    price_per_person_per_night: int = Field(alias="pricePerPersonPerNight", default=0)

    class Settings:
        name = "kalp_hotel_meal_plans"
