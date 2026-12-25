from fastapi import APIRouter
from app.api.routes.auth.register import router as register_router
from app.api.routes.auth.login import router as login_router
from app.api.routes.auth.magic import router as magic_router
from app.api.routes.auth.customers import router as customers_router
from app.api.routes.auth.customer_auth import router as customer_auth_router
from app.api.routes.auth.customer_travel import router as customer_travel_router
from app.api.routes.auth.sso import router as sso_router
from app.api.routes.auth.users import router as users_router
from app.api.routes.auth.profile import router as profile_router
from app.api.routes.auth.preferences import router as preferences_router
from app.api.routes.auth.business_workspace import router as business_workspace_router
from app.api.routes.auth.invitations import router as invitations_router
from app.api.routes.auth.password_change import router as password_change_router

router = APIRouter()
router.include_router(register_router)
router.include_router(login_router)
router.include_router(magic_router)
router.include_router(customers_router)
router.include_router(customer_auth_router)
router.include_router(customer_travel_router)
router.include_router(sso_router)
router.include_router(users_router)
router.include_router(profile_router)
router.include_router(preferences_router)
router.include_router(business_workspace_router)
router.include_router(invitations_router)
router.include_router(password_change_router)
