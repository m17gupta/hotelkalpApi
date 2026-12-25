from app.api.routes.media.routes import router as media_router
from app.api.routes.media.connection import router as connection_router
from app.api.routes.media.hotel import router as hotel_media_router

router = media_router
# Preserve the legacy empty upload path; static connection paths must precede /{id}.
router.routes[0:0] = connection_router.routes
router.include_router(hotel_media_router)
