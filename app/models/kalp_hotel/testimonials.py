from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelTestimonial(KalpHotelTimestampDocument):
    name: str = ""
    location: str | None = None
    text: str | None = None
    rating: int | None = None
    is_active: bool = True
    stay_date: str | None = None

    class Settings:
        name = "kalp_hotel_testimonials"
