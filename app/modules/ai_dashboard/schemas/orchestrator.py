from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

RunStatus = Literal['idle', 'queued', 'running', 'done', 'error']


class OrchestratorNodePosition(BaseModel):
    x: float = 0
    y: float = 0


class OrchestratorNode(BaseModel):
    id: str
    type: str
    position: OrchestratorNodePosition = Field(default_factory=OrchestratorNodePosition)
    data: dict[str, Any] = Field(default_factory=dict)


class OrchestratorEdge(BaseModel):
    id: str
    source: str
    target: str
    sourceHandle: Optional[str] = None
    targetHandle: Optional[str] = None
    type: Optional[str] = None
    animated: Optional[bool] = None


class WorkflowGraphPayload(BaseModel):
    tenant_id: Optional[str] = None
    nodes: list[OrchestratorNode]
    edges: list[OrchestratorEdge] = Field(default_factory=list)
    template_id: Optional[str] = None


class ValidationIssue(BaseModel):
    node_id: str
    node_type: str
    field: str
    level: Literal['error', 'warning'] = 'error'
    message: str


class ValidationResult(BaseModel):
    valid: bool
    issues: list[ValidationIssue] = Field(default_factory=list)


class NodeExecutionResult(BaseModel):
    node_id: str
    node_type: str
    status: RunStatus
    message: str
    duration_ms: int = 0


class WorkflowRunResult(BaseModel):
    run_id: str
    tenant_id: str
    status: Literal['completed', 'failed']
    started_at: datetime
    finished_at: datetime
    duration_ms: int
    execution_order: list[str] = Field(default_factory=list)
    node_results: list[NodeExecutionResult] = Field(default_factory=list)
    logs: list[str] = Field(default_factory=list)
    payload: dict[str, Any] = Field(default_factory=dict)


class WorkflowRunHistoryItem(BaseModel):
    run_id: str
    tenant_id: str
    status: Literal['completed', 'failed']
    started_at: datetime
    finished_at: datetime
    duration_ms: int
    template_id: Optional[str] = None


class WorkflowTemplateBase(BaseModel):
    name: str
    description: str = ''
    industry: str = 'general'


class WorkflowTemplateCreate(WorkflowTemplateBase):
    tenant_id: Optional[str] = None
    template_group: Optional[str] = None
    nodes: list[OrchestratorNode]
    edges: list[OrchestratorEdge] = Field(default_factory=list)


class WorkflowTemplateSummary(WorkflowTemplateBase):
    id: str
    is_builtin: bool = False
    tenant_id: Optional[str] = None
    template_group: Optional[str] = None
    version: int = 1
    updated_at: Optional[datetime] = None


class WorkflowTemplateDetail(WorkflowTemplateSummary):
    nodes: list[OrchestratorNode] = Field(default_factory=list)
    edges: list[OrchestratorEdge] = Field(default_factory=list)


class CopilotSuggestRequest(BaseModel):
    goal: str
    tenant_id: Optional[str] = None


class CopilotSuggestResponse(BaseModel):
    title: str
    summary: str
    nodes: list[OrchestratorNode] = Field(default_factory=list)
    edges: list[OrchestratorEdge] = Field(default_factory=list)


class WorkflowMetricsResponse(BaseModel):
    tenant_id: str
    total_runs: int = 0
    success_runs: int = 0
    failed_runs: int = 0
    success_rate: float = 0
    average_duration_ms: int = 0
    node_failure_breakdown: dict[str, int] = Field(default_factory=dict)
    last_run_at: Optional[datetime] = None
