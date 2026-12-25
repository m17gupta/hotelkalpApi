from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import PlainTextResponse

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.database import get_motor_client
from app.modules.ai_dashboard.core.metrics import metrics_registry

router = APIRouter(tags=["Observability"])


@router.get("/healthz")
async def healthz(request: Request, response: Response):
    checks: dict[str, dict[str, str]] = {}
    status = "ok"

    client = get_motor_client()
    try:
        await client.admin.command("ping")
        checks["mongo"] = {"status": "ok"}
    except Exception as exc:
        status = "degraded"
        checks["mongo"] = {"status": "down", "detail": str(exc)}

    runtime = getattr(request.app.state, "job_runtime", None)
    queue = getattr(request.app.state, "job_queue", None)
    if runtime is not None:
        runtime_stats = await runtime.stats()
        checks["jobs"] = {"status": "ok", "detail": str(runtime_stats)}
        metrics_registry.set_gauge("jobs_total", runtime_stats.get("total", 0))
        metrics_registry.set_gauge("jobs_running", runtime_stats.get("running", 0))
        metrics_registry.set_gauge("jobs_queued", runtime_stats.get("queued", 0))

    if queue is not None:
        queue_stats = await queue.stats()
        checks["queue"] = {"status": "ok", "detail": str(queue_stats)}
        metrics_registry.set_gauge("queue_depth", queue_stats.get("queue_depth", 0))
        metrics_registry.set_gauge("queue_workers", queue_stats.get("workers", 0))

    if status != "ok":
        response.status_code = 503

    return {
        "status": status,
        "service": "kalpos-api",
        "version": "4.0.0",
        "metrics_enabled": settings.METRICS_ENABLED,
        "checks": checks,
    }


@router.get("/metrics")
async def metrics_endpoint() -> PlainTextResponse:
    if not settings.METRICS_ENABLED:
        return PlainTextResponse("metrics disabled\n", status_code=404)
    payload = metrics_registry.render_prometheus()
    return PlainTextResponse(payload, media_type="text/plain; version=0.0.4")
