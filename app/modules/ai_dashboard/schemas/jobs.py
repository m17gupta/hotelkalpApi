from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

JobStatus = Literal["queued", "running", "completed", "failed", "cancelled"]


class JobAccepted(BaseModel):
    job_id: str
    status: JobStatus = "queued"
    kind: str
    tenant_id: Optional[str] = None
    message: str = "Job accepted."


class JobRecord(BaseModel):
    job_id: str
    kind: str
    status: JobStatus
    tenant_id: Optional[str] = None
    requested_by: str
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    progress: int = 0
    current_step: str = ""
    message: str = ""
    error: Optional[str] = None
    result: Optional[dict[str, Any]] = None
    payload: dict[str, Any] = Field(default_factory=dict)
    logs: list[str] = Field(default_factory=list)

