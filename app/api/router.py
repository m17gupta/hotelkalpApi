from fastapi import APIRouter

from app.api.routes import (
    ai_dashboard_bridge,
    auth,
    business_crm,
    health,
    hotel_enquiry_public,
    kalp_hotel,
    ledger,
    media,
    platform,
    restaurant,
    settings,
    travel,
)
from app.modules.ai_dashboard.router import ai_dashboard_router

api_router = APIRouter()

# Core health
api_router.include_router(health.router, tags=["health"])

# Hotel PMS, workspace, mobile operations & public enquiries
api_router.include_router(kalp_hotel.router, prefix="/hotel")
api_router.include_router(kalp_hotel.router, prefix="/kalp-hotel/api", include_in_schema=False)
api_router.include_router(hotel_enquiry_public.router)

# Restaurant / Hotel F&B (/restaurant/v1)
api_router.include_router(restaurant.router)

# Hotel & shared media (/media, /api/media)
api_router.include_router(media.router, prefix="/media", tags=["media"])
api_router.include_router(media.router, prefix="/api/media", include_in_schema=False)

# Travel / hotel integration (/travel)
api_router.include_router(travel.router, prefix="/travel", tags=["travel"])

# Shared identity, platform, CRM, settings, ledger & AI Dashboard dependencies
api_router.include_router(auth.router, prefix="/auth")
api_router.include_router(auth.router, prefix="/api/auth", include_in_schema=False)
api_router.include_router(platform.router, prefix="/platform", tags=["platform"])
api_router.include_router(platform.router, prefix="/api/platform", include_in_schema=False)
api_router.include_router(business_crm.router, prefix="/business/crm", tags=["business-crm"])
api_router.include_router(settings.router, prefix="/settings", tags=["settings"])
api_router.include_router(ledger.router)
api_router.include_router(ai_dashboard_bridge.router, include_in_schema=False)
api_router.include_router(ai_dashboard_router)
