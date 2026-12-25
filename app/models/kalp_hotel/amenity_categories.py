from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelAmenityCategory(KalpHotelTimestampDocument):
    name: str

    class Settings:
        name = "kalp_hotel_amenity_categories"
