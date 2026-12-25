from fastapi import APIRouter
from app.api.routes.settings.admin_theme import router as admin_theme_router
from app.api.routes.settings.email_theme import router as email_theme_router
from app.api.routes.settings.tags import router as tags_router
from app.api.routes.settings.secrets import router as secrets_router
from app.api.routes.settings.readiness import router as readiness_router
from app.api.routes.settings.email_system import router as email_system_router
from app.api.routes.settings.security import router as security_router
from app.api.routes.settings.modules import router as modules_router
from app.api.routes.settings.website_delivery import router as website_delivery_router

router = APIRouter()
router.include_router(admin_theme_router)
router.include_router(email_theme_router)
router.include_router(tags_router)
router.include_router(secrets_router)
router.include_router(readiness_router)
router.include_router(email_system_router)
router.include_router(security_router)
router.include_router(modules_router)
router.include_router(website_delivery_router)

