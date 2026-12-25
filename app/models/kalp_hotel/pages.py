from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelPage(KalpHotelTimestampDocument):
    title: str = ""
    slug: str = ""
    subtitle: str | None = None
    sections: list | None = None
    content: list | str | None = None
    meta_title: str | None = None
    meta_description: str | None = None
    image: str | None = None
    is_published: bool = False

    class Settings:
        name = "kalp_hotel_pages"
