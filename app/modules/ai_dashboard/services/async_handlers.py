from __future__ import annotations

from typing import Any

from app.modules.ai_dashboard.core.database import get_motor_client
from app.modules.ai_dashboard.schemas.onboarding import ReactFlowPayload, WebsiteBuildRequest
from app.modules.ai_dashboard.schemas.orchestrator import WorkflowGraphPayload
from app.modules.ai_dashboard.services.audit_service import write_audit_event
from app.modules.ai_dashboard.services.graph_parser import GraphParserService
from app.modules.ai_dashboard.services.tenant_provisioning import TenantProvisioningService
from app.modules.ai_dashboard.services.usage_service import get_usage_service
from app.modules.ai_dashboard.services.website_generation import WebsiteGenerationService


async def handle_onboarding_execute(job_id: str, payload: dict[str, Any], runtime) -> dict[str, Any]:
    client = get_motor_client()
    parser = GraphParserService()
    provisioner = TenantProvisioningService(motor_client=client)

    graph_payload = ReactFlowPayload.model_validate(payload.get("graph") or {})
    requested_by = str(payload.get("requested_by") or "system")
    role = str(payload.get("role") or "super_admin")

    await runtime.set_progress(job_id, progress=10, current_step="Parsing graph", message="Extracting business profile")
    profile = parser.parse(graph_payload)
    await runtime.append_log(job_id, f"Profile parsed for company={profile.company_name}")

    await runtime.set_progress(job_id, progress=45, current_step="Provisioning tenant", message="Creating tenant database and collections")
    result = await provisioner.provision(profile)

    await runtime.set_progress(job_id, progress=90, current_step="Finalizing", message="Saving master records")
    await runtime.append_log(job_id, f"Provisioned tenant={result.tenant_id}")
    await write_audit_event(
        client=client,
        action="onboarding.execute",
        actor=requested_by,
        role=role,
        tenant_id=result.tenant_id,
        resource_type="tenant",
        resource_id=result.tenant_id,
        metadata={
            "company_name": profile.company_name,
            "collections_created": result.collections_created,
            "execution_mode": "queue",
        },
    )
    return result.model_dump(mode="json")


async def handle_website_generate(job_id: str, payload: dict[str, Any], runtime) -> dict[str, Any]:
    usage = get_usage_service()
    client = get_motor_client()
    generator = WebsiteGenerationService(motor_client=client)

    tenant_id = str(payload.get("tenant_id") or "").strip()
    user_message = payload.get("user_message")
    requested_by = str(payload.get("requested_by") or "system")
    role = str(payload.get("role") or "business_admin")

    await runtime.set_progress(job_id, progress=15, current_step="Collecting context", message="Loading tenant business + brand settings")
    await runtime.append_log(job_id, f"Website generation started for tenant={tenant_id}")

    result = await generator.generate(
        WebsiteBuildRequest(
            tenant_id=tenant_id,
            user_message=user_message,
        )
    )

    await runtime.set_progress(job_id, progress=92, current_step="Persisting output", message="Storing generated build and QA metadata")
    await runtime.append_log(job_id, f"Website build created id={result.build_id}")
    await usage.record_usage(
        tenant_id=tenant_id,
        metric="website_generations",
        units=1,
        metadata={"build_id": result.build_id, "qa_score": result.qa_score},
    )
    await write_audit_event(
        client=client,
        action="website.generate",
        actor=requested_by,
        role=role,
        tenant_id=tenant_id,
        resource_type="website_build",
        resource_id=result.build_id,
        metadata={
            "qa_status": result.qa_status,
            "qa_score": result.qa_score,
            "execution_mode": "queue",
        },
    )
    return result.model_dump(mode="json")


async def handle_orchestrator_execute(job_id: str, payload: dict[str, Any], runtime) -> dict[str, Any]:
    from app.modules.ai_dashboard.routers.orchestrator_router import _run_workflow

    client = get_motor_client()
    usage = get_usage_service()

    tenant_id = str(payload.get("tenant_id") or "").strip()
    requested_by = str(payload.get("requested_by") or "system")
    role = str(payload.get("role") or "business_admin")
    graph_payload = WorkflowGraphPayload.model_validate(payload.get("graph") or {})

    await runtime.set_progress(
        job_id,
        progress=12,
        current_step="Validating graph",
        message="Checking node and edge constraints",
    )
    await runtime.append_log(job_id, f"Workflow requested by={requested_by} tenant={tenant_id}")

    result = await _run_workflow(graph_payload, tenant_id, client, requested_by)
    await runtime.set_progress(
        job_id,
        progress=90,
        current_step="Persisting run",
        message="Saving run history and metrics snapshot",
    )
    await runtime.append_log(job_id, f"Run completed status={result.status} run_id={result.run_id}")
    await usage.record_usage(
        tenant_id=tenant_id,
        metric="workflow_runs",
        units=1,
        metadata={"run_id": result.run_id, "status": result.status},
    )
    await write_audit_event(
        client=client,
        action="orchestrator.run.execute",
        actor=requested_by,
        role=role,
        tenant_id=tenant_id,
        resource_type="workflow_run",
        resource_id=result.run_id,
        metadata={
            "status": result.status,
            "node_count": len(graph_payload.nodes),
            "edge_count": len(graph_payload.edges),
            "execution_mode": "queue",
        },
    )
    return result.model_dump(mode="json")
