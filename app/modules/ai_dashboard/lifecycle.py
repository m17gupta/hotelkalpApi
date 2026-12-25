"""Lifespan startup and shutdown hooks for the integrated ai_dashboard module."""

from __future__ import annotations

import logging
from fastapi import FastAPI

logger = logging.getLogger(__name__)


async def start_ai_dashboard(app: FastAPI, *, skip_mongo_init: bool = False) -> None:
    if skip_mongo_init:
        return
    try:
        from app.modules.ai_dashboard.core.config import settings as ai_settings
        from app.modules.ai_dashboard.core.database import db as ai_db
        from app.modules.ai_dashboard.services.ai_training_service import get_ai_training_service
        from app.modules.ai_dashboard.services.async_handlers import (
            handle_onboarding_execute,
            handle_orchestrator_execute,
            handle_website_generate,
        )
        from app.modules.ai_dashboard.services.job_queue import JobQueue
        from app.modules.ai_dashboard.services.job_runtime import JobRuntime
        from app.modules.ai_dashboard.services.kalpbodh_service import get_kalpbodh_service
        from app.modules.ai_dashboard.services.language_service import get_language_service
        from app.modules.ai_dashboard.services.session_service import get_session_service
        from app.modules.ai_dashboard.services.system_log_service import get_system_log_service
        from app.modules.ai_dashboard.services.usage_service import get_usage_service

        collection = ai_db.get_client()[ai_settings.MONGODB_DB][ai_settings.JOB_STORE_COLLECTION]
        runtime = JobRuntime(job_collection=collection)
        await runtime.load_recent()
        queue = JobQueue(runtime=runtime)
        queue.register_handler(
            "onboarding.execute",
            lambda job_id, payload: handle_onboarding_execute(job_id, payload, runtime),
        )
        queue.register_handler(
            "website.generate",
            lambda job_id, payload: handle_website_generate(job_id, payload, runtime),
        )
        queue.register_handler(
            "orchestrator.execute",
            lambda job_id, payload: handle_orchestrator_execute(job_id, payload, runtime),
        )
        await queue.start()
        app.state.ai_dashboard_job_runtime = runtime
        app.state.ai_dashboard_job_queue = queue

        for label, coro in (
            ("auth_session", get_session_service().ensure_indexes()),
            ("usage", get_usage_service().ensure_indexes()),
            ("system_log", get_system_log_service().ensure_indexes()),
            ("ai_training", get_ai_training_service().ensure_indexes()),
            ("kalpbodh", get_kalpbodh_service().ensure_indexes()),
        ):
            try:
                await coro
            except Exception as exc:
                logger.warning("ai_dashboard %s index setup failed: %s", label, exc)

        try:
            language_service = get_language_service()
            await language_service.ensure_indexes()
            await language_service.seed_defaults()
        except Exception as exc:
            logger.warning("ai_dashboard language service setup failed: %s", exc)
    except Exception as exc:
        logger.warning("ai_dashboard startup skipped/degraded: %s", exc)


async def stop_ai_dashboard(app: FastAPI) -> None:
    queue = getattr(app.state, "ai_dashboard_job_queue", None)
    if queue is not None:
        try:
            await queue.stop()
        except Exception as exc:
            logger.warning("ai_dashboard job queue stop failed: %s", exc)
