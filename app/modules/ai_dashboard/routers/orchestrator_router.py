from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, status
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import PyMongoError

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.database import get_motor_client
from app.modules.ai_dashboard.schemas.orchestrator import (
    CopilotSuggestRequest,
    CopilotSuggestResponse,
    NodeExecutionResult,
    OrchestratorEdge,
    OrchestratorNode,
    ValidationIssue,
    ValidationResult,
    WorkflowGraphPayload,
    WorkflowMetricsResponse,
    WorkflowRunHistoryItem,
    WorkflowRunResult,
    WorkflowTemplateCreate,
    WorkflowTemplateDetail,
    WorkflowTemplateSummary,
)
from app.modules.ai_dashboard.schemas.jobs import JobAccepted
from app.modules.ai_dashboard.services.auth_service import get_current_auth_context, require_write_access
from app.modules.ai_dashboard.services.audit_service import write_audit_event
from app.modules.ai_dashboard.services.job_queue import JobQueue, get_job_queue
from app.modules.ai_dashboard.services.job_runtime import JobRuntime, get_job_runtime
from app.modules.ai_dashboard.services.usage_service import UsageService, get_usage_service
from app.modules.ai_dashboard.utils.bson import BsonConverter

router = APIRouter(prefix="/api/orchestrator", tags=["Workflow Orchestrator"])

_ALLOWED_NODE_TYPES = {"intake", "database", "agent", "marketing"}
_ALLOWED_AGENT_TYPES = {"kalpa", "veda", "chitra"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_budget(value: str) -> float | None:
    try:
        raw = str(value or "").strip().replace(",", "")
        if not raw:
            return None
        budget = float(raw)
        return budget if budget >= 0 else None
    except Exception:
        return None


def _slugify(value: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", (value or "").strip().lower()).strip("_")
    return base or "tenant"


def _append_log(logs: list[str], line: str) -> None:
    logs.append(f"[{datetime.now().strftime('%H:%M:%S')}] {line}")


def _resolve_tenant(auth_context: dict[str, Any], requested_tenant: str | None) -> str:
    role = str(auth_context.get("role") or "").strip().lower()
    auth_tenant = str(auth_context.get("tenant_id") or "").strip() or None
    candidate = (requested_tenant or "").strip()

    if role in {"business_admin", "business_manager", "operator", "viewer"}:
        if not auth_tenant:
            raise HTTPException(status_code=403, detail="Tenant context missing")
        if candidate and candidate != auth_tenant:
            raise HTTPException(status_code=403, detail="Cannot access another tenant context")
        return auth_tenant

    if role == "super_admin":
        return candidate or str(auth_context.get("db_name") or settings.MONGODB_DB)

    raise HTTPException(status_code=403, detail="Unsupported role for orchestrator")


def _build_execution_order(nodes: list[OrchestratorNode], edges: list[OrchestratorEdge]) -> list[str]:
    node_ids = {node.id for node in nodes}
    indegree: dict[str, int] = {node.id: 0 for node in nodes}
    adjacency: dict[str, list[str]] = {node.id: [] for node in nodes}

    for edge in edges:
        if edge.source not in node_ids or edge.target not in node_ids:
            continue
        adjacency[edge.source].append(edge.target)
        indegree[edge.target] = indegree.get(edge.target, 0) + 1

    queue = [node.id for node in nodes if indegree.get(node.id, 0) == 0]
    order: list[str] = []

    while queue:
        current = queue.pop(0)
        order.append(current)
        for neighbor in adjacency.get(current, []):
            indegree[neighbor] = indegree.get(neighbor, 0) - 1
            if indegree[neighbor] == 0:
                queue.append(neighbor)

    if len(order) < len(nodes):
        remaining = [node.id for node in nodes if node.id not in order]
        order.extend(remaining)

    return order


def _builtin_templates() -> list[dict[str, Any]]:
    return [
        {
            "id": "builtin:fashion-launch",
            "name": "Fashion Launch Pipeline",
            "description": "Intake -> strategy -> DB -> creative -> paid media launch",
            "industry": "retail",
            "is_builtin": True,
            "tenant_id": None,
            "template_group": "fashion-launch",
            "version": 1,
            "updated_at": _now(),
            "nodes": [
                {"id": "intake-fashion", "type": "intake", "position": {"x": 60, "y": 220}, "data": {"businessName": "Nova Fashion Studio", "industry": "retail", "runStatus": "idle"}},
                {"id": "agent-strategy", "type": "agent", "position": {"x": 400, "y": 90}, "data": {"agentType": "kalpa", "taskName": "Build summer campaign strategy", "runStatus": "idle"}},
                {"id": "database-main", "type": "database", "position": {"x": 400, "y": 330}, "data": {"dbName": "nova_fashion_db", "status": "idle", "runStatus": "idle"}},
                {"id": "agent-creative", "type": "agent", "position": {"x": 740, "y": 90}, "data": {"agentType": "chitra", "taskName": "Generate ad copy and visual themes", "runStatus": "idle"}},
                {"id": "marketing-launch", "type": "marketing", "position": {"x": 1060, "y": 220}, "data": {"platforms": ["Meta Ads", "Google Ads", "WhatsApp"], "budget": "120000", "runStatus": "idle"}},
            ],
            "edges": [
                {"id": "ex-e1", "source": "intake-fashion", "sourceHandle": "profile-out", "target": "agent-strategy", "targetHandle": "data-in", "type": "particle", "animated": True},
                {"id": "ex-e2", "source": "intake-fashion", "sourceHandle": "profile-out", "target": "database-main", "targetHandle": "config-in", "type": "particle", "animated": True},
                {"id": "ex-e3", "source": "agent-strategy", "sourceHandle": "result-out", "target": "agent-creative", "targetHandle": "data-in", "type": "particle", "animated": True},
                {"id": "ex-e4", "source": "agent-creative", "sourceHandle": "result-out", "target": "marketing-launch", "targetHandle": "strategy-in", "type": "particle", "animated": True},
                {"id": "ex-e5", "source": "database-main", "sourceHandle": "db-out", "target": "marketing-launch", "targetHandle": "strategy-in", "type": "particle", "animated": True},
            ],
        },
        {
            "id": "builtin:hotel-booking",
            "name": "Hotel Booking Growth",
            "description": "Hospitality pipeline with booking-centric marketing setup",
            "industry": "hospitality",
            "is_builtin": True,
            "tenant_id": None,
            "template_group": "hotel-booking",
            "version": 1,
            "updated_at": _now(),
            "nodes": [
                {"id": "intake-hotel", "type": "intake", "position": {"x": 60, "y": 220}, "data": {"businessName": "Azure Stay Hotel", "industry": "services", "runStatus": "idle"}},
                {"id": "agent-hotel", "type": "agent", "position": {"x": 390, "y": 110}, "data": {"agentType": "kalpa", "taskName": "Define booking funnel and seasonal offers", "runStatus": "idle"}},
                {"id": "db-hotel", "type": "database", "position": {"x": 390, "y": 330}, "data": {"dbName": "azure_stay_db", "status": "idle", "runStatus": "idle"}},
                {"id": "marketing-hotel", "type": "marketing", "position": {"x": 760, "y": 220}, "data": {"platforms": ["Google Ads", "Meta Ads", "SEO"], "budget": "250000", "runStatus": "idle"}},
            ],
            "edges": [
                {"id": "h-e1", "source": "intake-hotel", "target": "agent-hotel", "sourceHandle": "profile-out", "targetHandle": "data-in", "type": "particle", "animated": True},
                {"id": "h-e2", "source": "intake-hotel", "target": "db-hotel", "sourceHandle": "profile-out", "targetHandle": "config-in", "type": "particle", "animated": True},
                {"id": "h-e3", "source": "agent-hotel", "target": "marketing-hotel", "sourceHandle": "result-out", "targetHandle": "strategy-in", "type": "particle", "animated": True},
            ],
        },
        {
            "id": "builtin:saas-demand-gen",
            "name": "SaaS Demand Gen",
            "description": "Lead pipeline for SaaS onboarding and conversion",
            "industry": "saas",
            "is_builtin": True,
            "tenant_id": None,
            "template_group": "saas-demand-gen",
            "version": 1,
            "updated_at": _now(),
            "nodes": [
                {"id": "intake-saas", "type": "intake", "position": {"x": 60, "y": 220}, "data": {"businessName": "OrbitOps", "industry": "saas", "runStatus": "idle"}},
                {"id": "agent-saas", "type": "agent", "position": {"x": 380, "y": 220}, "data": {"agentType": "veda", "taskName": "Generate onboarding and lead nurture plan", "runStatus": "idle"}},
                {"id": "db-saas", "type": "database", "position": {"x": 700, "y": 220}, "data": {"dbName": "orbitops_db", "status": "idle", "runStatus": "idle"}},
                {"id": "marketing-saas", "type": "marketing", "position": {"x": 1020, "y": 220}, "data": {"platforms": ["Google Ads", "Email", "SEO"], "budget": "180000", "runStatus": "idle"}},
            ],
            "edges": [
                {"id": "s-e1", "source": "intake-saas", "target": "agent-saas", "sourceHandle": "profile-out", "targetHandle": "data-in", "type": "particle", "animated": True},
                {"id": "s-e2", "source": "agent-saas", "target": "db-saas", "sourceHandle": "result-out", "targetHandle": "config-in", "type": "particle", "animated": True},
                {"id": "s-e3", "source": "db-saas", "target": "marketing-saas", "sourceHandle": "db-out", "targetHandle": "strategy-in", "type": "particle", "animated": True},
            ],
        },
    ]


def _validate_graph(payload: WorkflowGraphPayload) -> ValidationResult:
    issues: list[ValidationIssue] = []

    if not payload.nodes:
        issues.append(ValidationIssue(node_id="workflow", node_type="graph", field="nodes", level="error", message="At least one node is required."))
        return ValidationResult(valid=False, issues=issues)

    node_map = {node.id: node for node in payload.nodes}

    for node in payload.nodes:
        node_type = str(node.type or "").strip().lower()
        if node_type not in _ALLOWED_NODE_TYPES:
            issues.append(ValidationIssue(node_id=node.id, node_type=node.type, field="type", level="error", message=f"Unsupported node type '{node.type}'."))
            continue

        data = node.data or {}

        if node_type == "intake":
            if not str(data.get("businessName") or "").strip():
                issues.append(ValidationIssue(node_id=node.id, node_type=node_type, field="businessName", level="error", message="Business name is required."))
            if not str(data.get("industry") or "").strip():
                issues.append(ValidationIssue(node_id=node.id, node_type=node_type, field="industry", level="error", message="Industry is required."))

        if node_type == "agent":
            agent_type = str(data.get("agentType") or "").strip().lower()
            if not agent_type:
                issues.append(ValidationIssue(node_id=node.id, node_type=node_type, field="agentType", level="error", message="Agent type is required."))
            elif agent_type not in _ALLOWED_AGENT_TYPES:
                issues.append(ValidationIssue(node_id=node.id, node_type=node_type, field="agentType", level="warning", message=f"Unknown agent type '{agent_type}'."))
            if not str(data.get("taskName") or "").strip():
                issues.append(ValidationIssue(node_id=node.id, node_type=node_type, field="taskName", level="warning", message="Task is empty. Default task will be applied."))

        if node_type == "database":
            if not str(data.get("dbName") or "").strip():
                issues.append(ValidationIssue(node_id=node.id, node_type=node_type, field="dbName", level="warning", message="Database name is empty. It will be inferred from business name."))

        if node_type == "marketing":
            platforms = data.get("platforms")
            if not isinstance(platforms, list) or len(platforms) == 0:
                issues.append(ValidationIssue(node_id=node.id, node_type=node_type, field="platforms", level="warning", message="No platform selected. Default platform will be used."))
            budget = _parse_budget(str(data.get("budget") or ""))
            if budget is None:
                issues.append(ValidationIssue(node_id=node.id, node_type=node_type, field="budget", level="warning", message="Budget missing or invalid. Default budget will be used."))

    for edge in payload.edges:
        if edge.source not in node_map:
            issues.append(ValidationIssue(node_id=edge.id, node_type="edge", field="source", level="error", message=f"Edge source '{edge.source}' does not exist."))
        if edge.target not in node_map:
            issues.append(ValidationIssue(node_id=edge.id, node_type="edge", field="target", level="error", message=f"Edge target '{edge.target}' does not exist."))

    valid = not any(issue.level == "error" for issue in issues)
    return ValidationResult(valid=valid, issues=issues)


async def _run_workflow(
    payload: WorkflowGraphPayload,
    tenant_id: str,
    client: AsyncIOMotorClient,
    requested_by: str,
) -> WorkflowRunResult:
    validation = _validate_graph(payload)
    if not validation.valid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "Workflow validation failed",
                "issues": [issue.model_dump() for issue in validation.issues],
            },
        )

    started_at = _now()
    logs: list[str] = []
    node_results: list[NodeExecutionResult] = []

    nodes = [OrchestratorNode(**node.model_dump()) for node in payload.nodes]
    edges = [OrchestratorEdge(**edge.model_dump()) for edge in payload.edges]

    node_map = {node.id: node for node in nodes}
    order = _build_execution_order(nodes, edges)
    _append_log(logs, f"Execution started for tenant '{tenant_id}' with {len(nodes)} nodes")

    failed = False

    for node_id in order:
        node = node_map.get(node_id)
        if not node:
            continue

        node_type = str(node.type)
        data = node.data or {}
        step_started = _now()
        data["runStatus"] = "running"
        _append_log(logs, f"Running {node_type} ({node_id})")

        try:
            message = "Completed"

            if node_type == "intake":
                business_name = str(data.get("businessName") or "").strip()
                industry = str(data.get("industry") or "").strip()
                if not business_name or not industry:
                    raise ValueError("Business name and industry are required")
                message = f"Business profile ready for '{business_name}'"

            if node_type == "agent":
                agent_type = str(data.get("agentType") or "kalpa")
                task_name = str(data.get("taskName") or "").strip()
                if not task_name:
                    task_name = "Generate business strategy summary"
                    data["taskName"] = task_name
                message = f"{agent_type} completed task"

            if node_type == "database":
                raw_name = str(data.get("dbName") or "").strip()
                intake_node = next((n for n in nodes if n.type == "intake"), None)
                base_name = str((intake_node.data if intake_node else {}).get("businessName") or "tenant")
                db_name = raw_name or f"{_slugify(base_name)}_db"
                data["dbName"] = db_name
                data["status"] = "ready"
                message = f"Database '{db_name}' provisioned"

            if node_type == "marketing":
                platforms = data.get("platforms")
                if not isinstance(platforms, list) or len(platforms) == 0:
                    data["platforms"] = ["Meta Ads"]
                budget = _parse_budget(str(data.get("budget") or ""))
                if budget is None:
                    data["budget"] = "50000"
                message = "Marketing plan generated"

            data["runStatus"] = "done"
            duration_ms = int((_now() - step_started).total_seconds() * 1000)
            node_results.append(NodeExecutionResult(
                node_id=node.id,
                node_type=node_type,
                status="done",
                message=message,
                duration_ms=duration_ms,
            ))
            _append_log(logs, message)
        except Exception as exc:
            failed = True
            data["runStatus"] = "error"
            duration_ms = int((_now() - step_started).total_seconds() * 1000)
            node_results.append(NodeExecutionResult(
                node_id=node.id,
                node_type=node_type,
                status="error",
                message=str(exc),
                duration_ms=duration_ms,
            ))
            _append_log(logs, f"ERROR in {node_type} ({node.id}): {exc}")
            break

    for node in nodes:
        status_value = str((node.data or {}).get("runStatus") or "idle")
        if status_value == "running":
            node.data["runStatus"] = "queued"

    finished_at = _now()
    duration_ms = int((finished_at - started_at).total_seconds() * 1000)
    final_status = "failed" if failed else "completed"

    _append_log(logs, f"Execution {final_status} in {duration_ms}ms")

    tenant_db = client[tenant_id]
    run_doc = {
        "tenant_id": tenant_id,
        "status": final_status,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "execution_order": order,
        "node_results": [item.model_dump() for item in node_results],
        "logs": logs,
        "payload": {
            "template_id": payload.template_id,
            "nodes": [node.model_dump() for node in nodes],
            "edges": [edge.model_dump() for edge in edges],
        },
        "created_at": _now(),
        "updated_at": _now(),
        "requested_by": requested_by,
    }

    inserted = await tenant_db["workflow_runs"].insert_one(run_doc)

    return WorkflowRunResult(
        run_id=str(inserted.inserted_id),
        tenant_id=tenant_id,
        status=final_status,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=duration_ms,
        execution_order=order,
        node_results=node_results,
        logs=logs,
        payload=run_doc["payload"],
    )


@router.get("/templates", response_model=list[WorkflowTemplateSummary])
async def list_templates(
    tenant_id: str | None = Query(None),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> list[WorkflowTemplateSummary]:
    effective_tenant = _resolve_tenant(auth_context, tenant_id)

    builtin = [WorkflowTemplateSummary(**tpl) for tpl in _builtin_templates()]

    master_db = client[settings.MONGODB_DB]
    tenant_query = {"$or": [{"tenant_id": None}, {"tenant_id": effective_tenant}]}
    latest_query = {"$or": [{"is_latest": True}, {"is_latest": {"$exists": False}}]}
    query = {"$and": [tenant_query, latest_query]}

    docs = await master_db["workflow_templates"].find(query).sort("updated_at", -1).to_list(length=100)
    custom = [
        WorkflowTemplateSummary(
            id=str(doc.get("_id")),
            name=str(doc.get("name") or "Template"),
            description=str(doc.get("description") or ""),
            industry=str(doc.get("industry") or "general"),
            is_builtin=False,
            tenant_id=doc.get("tenant_id"),
            template_group=str(doc.get("template_group") or _slugify(str(doc.get("name") or "template"))),
            version=int(doc.get("version") or 1),
            updated_at=doc.get("updated_at"),
        )
        for doc in docs
    ]

    return builtin + custom


@router.get("/templates/{template_id}", response_model=WorkflowTemplateDetail)
async def get_template(
    template_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> WorkflowTemplateDetail:
    effective_tenant = _resolve_tenant(auth_context, tenant_id)

    for tpl in _builtin_templates():
        if tpl["id"] == template_id:
            return WorkflowTemplateDetail(**tpl)

    master_db = client[settings.MONGODB_DB]
    try:
        oid = ObjectId(template_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Template not found") from exc

    doc = await master_db["workflow_templates"].find_one({"_id": oid})
    if not doc:
        raise HTTPException(status_code=404, detail="Template not found")

    allowed_tenant = doc.get("tenant_id")
    if allowed_tenant and allowed_tenant != effective_tenant and auth_context.get("role") != "super_admin":
        raise HTTPException(status_code=403, detail="Template does not belong to this tenant")

    return WorkflowTemplateDetail(
        id=str(doc.get("_id")),
        name=str(doc.get("name") or "Template"),
        description=str(doc.get("description") or ""),
        industry=str(doc.get("industry") or "general"),
        is_builtin=False,
        tenant_id=doc.get("tenant_id"),
        template_group=str(doc.get("template_group") or _slugify(str(doc.get("name") or "template"))),
        version=int(doc.get("version") or 1),
        updated_at=doc.get("updated_at"),
        nodes=[OrchestratorNode(**node) for node in doc.get("nodes") or []],
        edges=[OrchestratorEdge(**edge) for edge in doc.get("edges") or []],
    )


@router.post("/templates", response_model=WorkflowTemplateDetail, status_code=status.HTTP_201_CREATED)
async def create_template(
    payload: WorkflowTemplateCreate,
    auth_context: dict[str, Any] = Depends(require_write_access),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> WorkflowTemplateDetail:
    effective_tenant = _resolve_tenant(auth_context, payload.tenant_id)
    master_db = client[settings.MONGODB_DB]

    template_group = (payload.template_group or "").strip() or _slugify(payload.name)
    latest = await master_db["workflow_templates"].find_one(
        {"tenant_id": effective_tenant, "template_group": template_group},
        sort=[("version", -1), ("updated_at", -1)],
    )
    version = int((latest or {}).get("version") or 0) + 1
    supersedes_id = str(latest.get("_id")) if latest else None

    if latest:
        await master_db["workflow_templates"].update_one(
            {"_id": latest.get("_id")},
            {"$set": {"is_latest": False, "updated_at": _now()}},
        )

    doc = {
        "name": payload.name.strip() or "Untitled Template",
        "description": payload.description,
        "industry": payload.industry or "general",
        "tenant_id": effective_tenant,
        "template_group": template_group,
        "version": version,
        "is_latest": True,
        "supersedes_id": supersedes_id,
        "nodes": [node.model_dump() for node in payload.nodes],
        "edges": [edge.model_dump() for edge in payload.edges],
        "created_by": auth_context.get("username"),
        "created_at": _now(),
        "updated_at": _now(),
    }

    inserted = await master_db["workflow_templates"].insert_one(doc)

    await write_audit_event(
        client=client,
        action="orchestrator.template.create",
        actor=str(auth_context.get("username") or ""),
        role=str(auth_context.get("role") or ""),
        tenant_id=effective_tenant,
        resource_type="workflow_template",
        resource_id=str(inserted.inserted_id),
        metadata={
            "template_group": template_group,
            "version": version,
            "supersedes_id": supersedes_id,
        },
    )

    return WorkflowTemplateDetail(
        id=str(inserted.inserted_id),
        name=doc["name"],
        description=doc["description"],
        industry=doc["industry"],
        is_builtin=False,
        tenant_id=effective_tenant,
        template_group=template_group,
        version=version,
        updated_at=doc["updated_at"],
        nodes=payload.nodes,
        edges=payload.edges,
    )


@router.post("/validate", response_model=ValidationResult)
async def validate_workflow(
    payload: WorkflowGraphPayload,
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
) -> ValidationResult:
    _resolve_tenant(auth_context, payload.tenant_id)
    return _validate_graph(payload)


@router.post("/runs/execute", response_model=WorkflowRunResult)
async def execute_workflow(
    payload: WorkflowGraphPayload,
    auth_context: dict[str, Any] = Depends(require_write_access),
    client: AsyncIOMotorClient = Depends(get_motor_client),
    usage: UsageService = Depends(get_usage_service),
) -> WorkflowRunResult:
    tenant_id = _resolve_tenant(auth_context, payload.tenant_id)
    await usage.ensure_capacity(
        tenant_id=tenant_id,
        metric=UsageService.METRIC_WORKFLOW_RUNS,
        units=1,
    )
    result = await _run_workflow(payload, tenant_id, client, str(auth_context.get("username") or ""))
    await usage.record_usage(
        tenant_id=tenant_id,
        metric=UsageService.METRIC_WORKFLOW_RUNS,
        units=1,
        metadata={"run_id": result.run_id, "mode": "sync"},
    )
    await write_audit_event(
        client=client,
        action="orchestrator.run.execute",
        actor=str(auth_context.get("username") or ""),
        role=str(auth_context.get("role") or ""),
        tenant_id=tenant_id,
        resource_type="workflow_run",
        resource_id=result.run_id,
        metadata={
            "status": result.status,
            "node_count": len(payload.nodes),
            "edge_count": len(payload.edges),
        },
    )
    return result


@router.post("/runs/execute-async", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
async def execute_workflow_async(
    payload: WorkflowGraphPayload,
    auth_context: dict[str, Any] = Depends(require_write_access),
    runtime: JobRuntime = Depends(get_job_runtime),
    queue: JobQueue = Depends(get_job_queue),
    usage: UsageService = Depends(get_usage_service),
) -> JobAccepted:
    tenant_id = _resolve_tenant(auth_context, payload.tenant_id)
    username = str(auth_context.get("username") or "")
    await usage.ensure_capacity(
        tenant_id=tenant_id,
        metric=UsageService.METRIC_WORKFLOW_RUNS,
        units=1,
    )

    job = await runtime.create_job(
        kind="orchestrator.execute",
        requested_by=username or "system",
        tenant_id=tenant_id,
        payload={
            "tenant_id": tenant_id,
            "nodes": len(payload.nodes),
            "edges": len(payload.edges),
            "template_id": payload.template_id,
        },
    )

    await queue.enqueue(
        kind="orchestrator.execute",
        job_id=job.job_id,
        payload={
            "tenant_id": tenant_id,
            "graph": payload.model_dump(mode="python"),
            "requested_by": username or "system",
            "role": str(auth_context.get("role") or "business_admin"),
        },
    )
    return JobAccepted(
        job_id=job.job_id,
        status=job.status,
        kind=job.kind,
        tenant_id=tenant_id,
        message="Workflow execution queued. Track via /api/jobs/{job_id}.",
    )


@router.get("/runs/history", response_model=list[WorkflowRunHistoryItem])
async def run_history(
    tenant_id: str | None = Query(None),
    limit: int = Query(20, ge=1, le=200),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> list[WorkflowRunHistoryItem]:
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    tenant_db = client[effective_tenant]

    docs = await tenant_db["workflow_runs"].find({}).sort("started_at", -1).limit(limit).to_list(length=limit)

    return [
        WorkflowRunHistoryItem(
            run_id=str(doc.get("_id")),
            tenant_id=effective_tenant,
            status=str(doc.get("status") or "failed"),
            started_at=doc.get("started_at"),
            finished_at=doc.get("finished_at"),
            duration_ms=int(doc.get("duration_ms") or 0),
            template_id=(doc.get("payload") or {}).get("template_id"),
        )
        for doc in docs
    ]


@router.get("/runs/{run_id}", response_model=WorkflowRunResult)
async def get_run(
    run_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> WorkflowRunResult:
    effective_tenant = _resolve_tenant(auth_context, tenant_id)

    try:
        oid = ObjectId(run_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc

    tenant_db = client[effective_tenant]
    doc = await tenant_db["workflow_runs"].find_one({"_id": oid})
    if not doc:
        raise HTTPException(status_code=404, detail="Run not found")

    payload = BsonConverter.convert(doc.get("payload") or {})
    node_results = [NodeExecutionResult(**item) for item in (doc.get("node_results") or [])]

    return WorkflowRunResult(
        run_id=str(doc.get("_id")),
        tenant_id=effective_tenant,
        status=str(doc.get("status") or "failed"),
        started_at=doc.get("started_at"),
        finished_at=doc.get("finished_at"),
        duration_ms=int(doc.get("duration_ms") or 0),
        execution_order=list(doc.get("execution_order") or []),
        node_results=node_results,
        logs=list(doc.get("logs") or []),
        payload=payload,
    )


@router.post("/runs/{run_id}/replay", response_model=WorkflowRunResult)
async def replay_run(
    run_id: str,
    tenant_id: str | None = Query(None),
    auth_context: dict[str, Any] = Depends(require_write_access),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> WorkflowRunResult:
    effective_tenant = _resolve_tenant(auth_context, tenant_id)

    try:
        oid = ObjectId(run_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc

    tenant_db = client[effective_tenant]
    doc = await tenant_db["workflow_runs"].find_one({"_id": oid})
    if not doc:
        raise HTTPException(status_code=404, detail="Run not found")

    payload_doc = doc.get("payload") or {}
    payload = WorkflowGraphPayload(
        tenant_id=effective_tenant,
        template_id=payload_doc.get("template_id"),
        nodes=[OrchestratorNode(**item) for item in payload_doc.get("nodes") or []],
        edges=[OrchestratorEdge(**item) for item in payload_doc.get("edges") or []],
    )

    result = await _run_workflow(payload, effective_tenant, client, str(auth_context.get("username") or ""))
    await write_audit_event(
        client=client,
        action="orchestrator.run.replay",
        actor=str(auth_context.get("username") or ""),
        role=str(auth_context.get("role") or ""),
        tenant_id=effective_tenant,
        resource_type="workflow_run",
        resource_id=result.run_id,
        metadata={"source_run_id": run_id, "status": result.status},
    )
    return result


@router.post("/copilot/suggest", response_model=CopilotSuggestResponse)
async def copilot_suggest(
    payload: CopilotSuggestRequest,
    auth_context: dict[str, Any] = Depends(require_write_access),
) -> CopilotSuggestResponse:
    _resolve_tenant(auth_context, payload.tenant_id)

    goal = (payload.goal or "").strip()
    if not goal:
        raise HTTPException(status_code=422, detail="Goal is required")

    lower = goal.lower()

    if any(keyword in lower for keyword in ["hotel", "resort", "room", "booking"]):
        template = next(tpl for tpl in _builtin_templates() if tpl["id"] == "builtin:hotel-booking")
        return CopilotSuggestResponse(
            title="Hotel Booking Growth",
            summary="Generated hospitality workflow with booking-focused strategy and marketing.",
            nodes=[OrchestratorNode(**item) for item in template["nodes"]],
            edges=[OrchestratorEdge(**item) for item in template["edges"]],
        )

    if any(keyword in lower for keyword in ["saas", "software", "b2b", "onboarding"]):
        template = next(tpl for tpl in _builtin_templates() if tpl["id"] == "builtin:saas-demand-gen")
        return CopilotSuggestResponse(
            title="SaaS Demand Generation",
            summary="Generated SaaS acquisition workflow with onboarding and nurture focus.",
            nodes=[OrchestratorNode(**item) for item in template["nodes"]],
            edges=[OrchestratorEdge(**item) for item in template["edges"]],
        )

    template = next(tpl for tpl in _builtin_templates() if tpl["id"] == "builtin:fashion-launch")
    return CopilotSuggestResponse(
        title="Retail/Fashion Launch",
        summary="Generated performance workflow with strategy, data provisioning, and paid channel setup.",
        nodes=[OrchestratorNode(**item) for item in template["nodes"]],
        edges=[OrchestratorEdge(**item) for item in template["edges"]],
    )


@router.get("/metrics", response_model=WorkflowMetricsResponse)
async def workflow_metrics(
    tenant_id: str | None = Query(None),
    auth_context: dict[str, Any] = Depends(get_current_auth_context),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> WorkflowMetricsResponse:
    effective_tenant = _resolve_tenant(auth_context, tenant_id)
    tenant_db = client[effective_tenant]

    try:
        docs = await tenant_db["workflow_runs"].find({}).sort("started_at", -1).to_list(length=500)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail=f"Failed to load metrics: {exc}") from exc

    total_runs = len(docs)
    success_runs = sum(1 for doc in docs if str(doc.get("status") or "") == "completed")
    failed_runs = total_runs - success_runs
    average_duration = int(sum(int(doc.get("duration_ms") or 0) for doc in docs) / total_runs) if total_runs else 0
    success_rate = round((success_runs / total_runs) * 100, 2) if total_runs else 0

    node_failure_breakdown: dict[str, int] = {}
    for doc in docs:
        for result in doc.get("node_results") or []:
            if str(result.get("status") or "") != "error":
                continue
            node_type = str(result.get("node_type") or "unknown")
            node_failure_breakdown[node_type] = node_failure_breakdown.get(node_type, 0) + 1

    last_run_at = docs[0].get("started_at") if docs else None

    return WorkflowMetricsResponse(
        tenant_id=effective_tenant,
        total_runs=total_runs,
        success_runs=success_runs,
        failed_runs=failed_runs,
        success_rate=success_rate,
        average_duration_ms=average_duration,
        node_failure_breakdown=node_failure_breakdown,
        last_run_at=last_run_at,
    )
