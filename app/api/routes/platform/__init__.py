from fastapi import APIRouter
from app.api.routes.platform.registry import router as registry_router
from app.api.routes.platform.agencies import router as agencies_router
from app.api.routes.platform.tenants import router as tenants_router
from app.api.routes.platform.blueprint import router as blueprint_router
from app.api.routes.platform.audit import router as audit_router
from app.api.routes.platform.storage import router as storage_router
from app.api.routes.platform.business_onboarding import router as business_onboarding_router
from app.api.routes.platform.synchronization import router as synchronization_router
from app.api.routes.platform.configuration import router as configuration_router
from app.api.routes.platform.readiness import router as readiness_router
from app.api.routes.platform.admin_experience import router as admin_experience_router
from app.api.routes.platform.vertical_definitions import router as vertical_definitions_router
from app.api.routes.platform.commercial import router as commercial_router
from app.api.routes.platform.governance import router as governance_router
from app.api.routes.platform.website_samples import router as website_samples_router
from app.api.routes.platform.email import router as email_router
from app.api.routes.platform.engineering_governance import router as engineering_governance_router
from app.api.routes.platform.business_allocations import router as business_allocations_router

router = APIRouter()
router.include_router(registry_router)
router.include_router(agencies_router)
router.include_router(tenants_router)
router.include_router(blueprint_router)
router.include_router(audit_router)
router.include_router(storage_router)
router.include_router(business_onboarding_router)
router.include_router(synchronization_router)
router.include_router(configuration_router)
router.include_router(readiness_router)
router.include_router(admin_experience_router)
router.include_router(vertical_definitions_router)
router.include_router(commercial_router)
router.include_router(governance_router)
router.include_router(website_samples_router)
router.include_router(email_router)
router.include_router(engineering_governance_router)
router.include_router(business_allocations_router)
from .review_work import router as review_work_router
router.include_router(review_work_router)

from .mcp_catalog import router as mcp_catalog_router
router.include_router(mcp_catalog_router)
