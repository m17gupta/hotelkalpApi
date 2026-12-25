from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.modules.ai_dashboard.schemas.jobs import JobRecord
from app.modules.ai_dashboard.services.auth_service import get_current_auth_context, get_current_auth_context_optional
from app.modules.ai_dashboard.services.job_runtime import JobRuntime, get_job_runtime

router = APIRouter(prefix="/api/jobs", tags=["Jobs"])


def _ensure_job_access(job: JobRecord, auth_context: dict) -> None:
    role = str(auth_context.get("role") or "").strip().lower()
    tenant_id = str(auth_context.get("tenant_id") or "").strip() or None

    if role == "super_admin":
        return

    if job.tenant_id and tenant_id == job.tenant_id:
        return

    raise HTTPException(status_code=403, detail="Cannot access this job.")


@router.get("", response_model=list[JobRecord])
async def list_jobs(
    limit: int = Query(30, ge=1, le=200),
    auth_context: dict = Depends(get_current_auth_context),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> list[JobRecord]:
    role = str(auth_context.get("role") or "").strip().lower()
    tenant_id = str(auth_context.get("tenant_id") or "").strip() or None
    if role == "super_admin":
        return await runtime.list_jobs(limit=limit)
    return await runtime.list_jobs(tenant_id=tenant_id, limit=limit)


@router.get("/{job_id}", response_model=JobRecord)
async def get_job(
    job_id: str,
    auth_context: dict = Depends(get_current_auth_context),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> JobRecord:
    row = await runtime.get_job(job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    _ensure_job_access(row, auth_context)
    return row


@router.get("/{job_id}/stream")
async def stream_job(
    job_id: str,
    auth_context: dict = Depends(get_current_auth_context_optional),
    runtime: JobRuntime = Depends(get_job_runtime),
):
    row = await runtime.get_job(job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    _ensure_job_access(row, auth_context)

    return StreamingResponse(
        runtime.stream(job_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
