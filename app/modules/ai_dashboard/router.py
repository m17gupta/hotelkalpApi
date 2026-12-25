"""Router composition for the integrated Kalp AI Dashboard module."""

from fastapi import APIRouter

from app.modules.ai_dashboard.routers import (
    ai_terminal_router,
    ai_training_router,
    auth_router,
    business_assistant_router,
    commerce_router,
    config_router,
    data_router,
    db_source_router,
    diagnostic_router,
    jobs_router,
    kalpbodh_router,
    knowledge_router,
    language_router,
    learning_router,
    observability_router,
    onboarding_router,
    orchestrator_router,
    permission_admin_router,
    platform_permissions_router,
    platform_registry_router,
    sentinel_router,
    system_logs_router,
    tenant_settings_router,
    usage_router,
)
from app.modules.ai_dashboard.services import kalpa_auth
from app.modules.ai_dashboard.services.ai_council.orchestrator import router as agency_router

ai_dashboard_router = APIRouter()

# Core & Data Explorer
ai_dashboard_router.include_router(auth_router.router)
ai_dashboard_router.include_router(data_router.router)
ai_dashboard_router.include_router(diagnostic_router.router)
ai_dashboard_router.include_router(db_source_router.router)

# KalpOS Onboarding, Orchestrator, Training, Platform & Ops
ai_dashboard_router.include_router(config_router.router)
ai_dashboard_router.include_router(onboarding_router.router)
ai_dashboard_router.include_router(orchestrator_router.router)
ai_dashboard_router.include_router(ai_training_router.router)
ai_dashboard_router.include_router(jobs_router.router)
ai_dashboard_router.include_router(usage_router.router)
ai_dashboard_router.include_router(observability_router.router)
ai_dashboard_router.include_router(system_logs_router.router)
ai_dashboard_router.include_router(platform_registry_router.router)
ai_dashboard_router.include_router(platform_permissions_router.router)
ai_dashboard_router.include_router(language_router.router)
ai_dashboard_router.include_router(kalpbodh_router.router)
ai_dashboard_router.include_router(ai_terminal_router.router)
ai_dashboard_router.include_router(commerce_router.router)
ai_dashboard_router.include_router(tenant_settings_router.router)
ai_dashboard_router.include_router(permission_admin_router.router)

# Kalpa AI Training Center, Knowledge, Learning, Council & Sentinel
ai_dashboard_router.include_router(kalpa_auth.router)
ai_dashboard_router.include_router(knowledge_router.router, prefix="/v1/knowledge", tags=["Knowledge Management"])
ai_dashboard_router.include_router(learning_router.router, prefix="/v1/learning", tags=["Continuous Learning"])
ai_dashboard_router.include_router(agency_router, prefix="/v1/agency", tags=["AI Agent Council"])
ai_dashboard_router.include_router(sentinel_router.router, prefix="/v1/sentinel", tags=["Sentinel Code/Prompt Generation"])
ai_dashboard_router.include_router(business_assistant_router.router)
