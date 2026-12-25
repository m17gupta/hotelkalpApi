from app.models.kalp_hotel.base import KalpHotelTimestampDocument


class KalpHotelGallery(KalpHotelTimestampDocument):
    media_asset_id: str | None = None
    url: str = ""
    label: str | None = None
    order: int | None = None

    class Settings:
        name = "kalp_hotel_gallery"
