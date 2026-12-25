"""
routers/onboarding_router.py
-----------------------------
Handles the execution of the Visual Business Onboarding Workflow.

Endpoint:
    POST /api/workflows/onboarding/execute

Flow:
    Frontend (React Flow Canvas)
        → POST graph payload
        → GraphParserService   (extract NewBusinessProfile from nodes)
        → TenantProvisioningService  (write to new tenant DB)
        → Return OnboardingResult

Authentication:
    JWT protected via the existing get_current_mongo_uri dependency.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, status
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import PyMongoError, ServerSelectionTimeoutError

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.database import get_motor_client
from app.modules.ai_dashboard.schemas.onboarding import (
    OnboardingResult,
    ReactFlowPayload,
    WebsiteBuildPreview,
    WebsiteDeploymentItem,
    WebsiteBuildRequest,
    WebsiteBuildResult,
    WebsitePublishRequest,
    WebsitePublishResult,
    WebsiteRollbackRequest,
    WebsiteRollbackResult,
    OnboardingBusinessInput,
    OnboardingBusinessEnvelope,
)
from app.modules.ai_dashboard.schemas.jobs import JobAccepted
from app.modules.ai_dashboard.utils.bson import BsonConverter
from app.modules.ai_dashboard.utils.sanitize import sanitize_search_input
from app.modules.ai_dashboard.services.auth_service import (
    get_current_auth_context,
    get_current_mongo_uri,
    require_super_admin,
    require_write_access,
)
from app.modules.ai_dashboard.services.graph_parser import GraphParserService
from app.modules.ai_dashboard.services.job_queue import JobQueue, get_job_queue
from app.modules.ai_dashboard.services.job_runtime import JobRuntime, get_job_runtime
from app.modules.ai_dashboard.services.audit_service import write_audit_event
from app.modules.ai_dashboard.services.tenant_provisioning import TenantProvisioningService
from app.modules.ai_dashboard.services.usage_service import UsageService, get_usage_service
from app.modules.ai_dashboard.services.website_generation import WebsiteGenerationService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/workflows", tags=["Onboarding Workflow"])


# ── DI factories ─────────────────────────────────────────────────────────────

def get_graph_parser() -> GraphParserService:
    """Stateless — a new instance per request is fine."""
    return GraphParserService()


def get_provisioning_service(
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> TenantProvisioningService:
    return TenantProvisioningService(motor_client=client)


def get_website_generation_service(
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> WebsiteGenerationService:
    return WebsiteGenerationService(motor_client=client)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_tenant_for_website(auth_context: dict, tenant_id: str | None) -> str:
    requested_tenant = (tenant_id or "").strip()
    role = str(auth_context.get("role") or "").strip().lower()
    auth_tenant = auth_context.get("tenant_id")

    if role != "super_admin":
        if requested_tenant and requested_tenant != auth_tenant:
            raise HTTPException(status_code=403, detail="Cannot access another tenant")
        requested_tenant = auth_tenant

    if not requested_tenant:
        raise HTTPException(status_code=422, detail="tenant_id is required")

    return requested_tenant


@router.get(
    "/onboarding/businesses",
    summary="List onboarded businesses",
    description="Returns all onboarded businesses registered in the master collection.",
)
async def list_onboarded_businesses(
    q: str | None = Query(
        None,
        description="Search by company name, tenant id, tenant key, public slug, domain, or admin email",
    ),
    limit: int = Query(100, ge=1, le=500),
    skip: int = Query(0, ge=0),
    _admin_context: dict = Depends(require_super_admin),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> dict:
    try:
        master_db = client[settings.MONGODB_DB]
        query = {}
        safe_q = sanitize_search_input(q, max_len=120)
        if safe_q:
            search = re.escape(safe_q)
            query = {
                "$or": [
                    {"company_name": {"$regex": search, "$options": "i"}},
                    {"tenant_id": {"$regex": search, "$options": "i"}},
                    {"tenant_key": {"$regex": search, "$options": "i"}},
                    {"primary_domain": {"$regex": search, "$options": "i"}},
                    {"public_profile.slug": {"$regex": search, "$options": "i"}},
                    {"public_profile.primary_domain": {"$regex": search, "$options": "i"}},
                    {"admin_email": {"$regex": search, "$options": "i"}},
                ]
            }

        total = await master_db["onboarded_businesses"].count_documents(query)
        cursor = (
            master_db["onboarded_businesses"]
            .find(query)
            .sort("created_at", -1)
            .skip(skip)
            .limit(limit)
        )
        docs = await cursor.to_list(length=limit)
        records = BsonConverter.convert(docs)
        return {"total": total, "count": len(records), "items": records}
    except ServerSelectionTimeoutError as exc:
        logger.error("Mongo connection timeout while listing onboarded businesses: %s", exc)
        raise HTTPException(
            status_code=503,
            detail=(
                "Database is temporarily unreachable. "
                "Please check MongoDB Atlas network access/cluster status and try again."
            ),
        ) from exc
    except PyMongoError as exc:
        logger.error("Mongo error while listing onboarded businesses: %s", exc)
        raise HTTPException(status_code=503, detail="Could not fetch onboarded businesses right now.") from exc


# ── Endpoint ─────────────────────────────────────────────────────────────────

@router.post(
    "/onboarding/execute",
    response_model=OnboardingResult,
    status_code=status.HTTP_201_CREATED,
    summary="Execute a visual onboarding workflow",
    description=(
        "Accepts the full React Flow graph JSON (nodes + edges), "
        "parses the business data, and provisions an isolated MongoDB "
        "database for the new tenant."
    ),
)
async def execute_onboarding(
    payload: ReactFlowPayload,
    admin_context: dict = Depends(require_super_admin),
    parser: GraphParserService = Depends(get_graph_parser),
    provisioner: TenantProvisioningService = Depends(get_provisioning_service),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> OnboardingResult:
    """
    Full Visual Onboarding Pipeline:

    1. GraphParserService.parse()       → NewBusinessProfile
    2. TenantProvisioningService.provision() → OnboardingResult

    Sample curl (after obtaining JWT from /api/auth/connect):

        curl -X POST http://localhost:8000/api/workflows/onboarding/execute \\
          -H "Authorization: Bearer <token>" \\
          -H "Content-Type: application/json" \\
          -d '{
            "nodes": [
              {"id":"n1","type":"businessSetupNode","position":{"x":0,"y":0},
               "data":{"industry":"saas","primaryDomain":"www.demo.com"}},
              {"id":"n2","type":"accountDetailsNode","position":{"x":300,"y":0},
               "data":{"company_name":"Demo Inc","admin_name":"Alice",
                       "admin_email":"alice@demo.com","admin_password":"secret123"}},
              {"id":"n3","type":"brandingNode","position":{"x":600,"y":0},
               "data":{"primary_color":"#6366f1","accent_color":"#ec4899"}}
            ],
            "edges": [
              {"id":"e1","source":"n1","target":"n2"},
              {"id":"e2","source":"n2","target":"n3"}
            ]
          }'
    """
    logger.info(
        "Onboarding execute called. Nodes: %d, Edges: %d",
        len(payload.nodes), len(payload.edges),
    )

    # Step 1 — Parse the graph into a clean business profile
    profile = parser.parse(payload)

    # Step 2 — Provision the tenant database
    result = await provisioner.provision(profile)

    await write_audit_event(
        client=client,
        action="onboarding.execute",
        actor=str(admin_context.get("username") or ""),
        role=str(admin_context.get("role") or ""),
        tenant_id=result.tenant_id,
        resource_type="tenant",
        resource_id=result.tenant_id,
        metadata={
            "company_name": profile.company_name,
            "collections_created": result.collections_created,
        },
    )

    return result


@router.post(
    "/onboarding/business",
    response_model=OnboardingBusinessEnvelope,
    status_code=status.HTTP_201_CREATED,
    summary="Simple module-based business onboarding",
    description="Provisions a tenant and seeds modules using the kalpzero simple schema.",
)
async def onboard_business_simple(
    payload: OnboardingBusinessInput,
    admin_context: dict = Depends(require_super_admin),
    provisioner: TenantProvisioningService = Depends(get_provisioning_service),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> OnboardingBusinessEnvelope:
    logger.info("Simple business onboarding called for tenant: %s", payload.tenant_key)
    
    try:
        requested_by = str(admin_context.get("username") or "system")
        envelope = await provisioner.provision_business(payload, requested_by=requested_by)
        
        await write_audit_event(
            client=client,
            action="onboarding.execute_simple",
            actor=requested_by,
            role=str(admin_context.get("role") or ""),
            tenant_id=envelope.data.tenant_id,
            resource_type="tenant",
            resource_id=envelope.data.tenant_id,
            metadata={
                "company_name": payload.business_name,
                "tenant_key": payload.tenant_key,
                "modules": payload.enabled_module_keys,
            },
        )
        
        return envelope
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post(
    "/onboarding/execute-async",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Execute onboarding in background",
)
async def execute_onboarding_async(
    payload: ReactFlowPayload,
    admin_context: dict = Depends(require_super_admin),
    runtime: JobRuntime = Depends(get_job_runtime),
    queue: JobQueue = Depends(get_job_queue),
) -> JobAccepted:
    job = await runtime.create_job(
        kind="onboarding.execute",
        requested_by=str(admin_context.get("username") or "system"),
        payload={"nodes": len(payload.nodes), "edges": len(payload.edges)},
    )

    await queue.enqueue(
        kind="onboarding.execute",
        job_id=job.job_id,
        payload={
            "graph": payload.model_dump(mode="python"),
            "requested_by": str(admin_context.get("username") or "system"),
            "role": str(admin_context.get("role") or "super_admin"),
        },
    )
    return JobAccepted(
        job_id=job.job_id,
        status=job.status,
        kind=job.kind,
        tenant_id=job.tenant_id,
        message="Onboarding job queued. Track via /api/jobs/{job_id}.",
    )


@router.post(
    "/onboarding/generate-website",
    response_model=WebsiteBuildResult,
    status_code=status.HTTP_201_CREATED,
    summary="Generate website for an onboarded tenant",
    description=(
        "Runs the AI Council website pipeline for an existing tenant and "
        "stores the generated output in tenant collection 'generated_websites'."
    ),
)
async def generate_website(
    payload: WebsiteBuildRequest,
    _mongo_uri: str = Depends(get_current_mongo_uri),
    auth_context: dict = Depends(require_write_access),
    generator: WebsiteGenerationService = Depends(get_website_generation_service),
    client: AsyncIOMotorClient = Depends(get_motor_client),
    usage: UsageService = Depends(get_usage_service),
) -> WebsiteBuildResult:
    requested_tenant = _resolve_tenant_for_website(auth_context, payload.tenant_id)
    role = auth_context.get("role")

    logger.info(
        "Website generation requested for tenant=%s by user=%s role=%s",
        requested_tenant,
        auth_context.get("username"),
        role,
    )

    await usage.ensure_capacity(
        tenant_id=requested_tenant,
        metric=UsageService.METRIC_WEBSITE_GENERATIONS,
        units=1,
    )

    result = await generator.generate(
        WebsiteBuildRequest(
            tenant_id=requested_tenant,
            user_message=payload.user_message,
        )
    )
    await write_audit_event(
        client=client,
        action="website.generate",
        actor=str(auth_context.get("username") or ""),
        role=str(auth_context.get("role") or ""),
        tenant_id=requested_tenant,
        resource_type="website_build",
        resource_id=result.build_id,
        metadata={"qa_status": result.qa_status, "qa_score": result.qa_score},
    )
    await usage.record_usage(
        tenant_id=requested_tenant,
        metric=UsageService.METRIC_WEBSITE_GENERATIONS,
        units=1,
        metadata={"build_id": result.build_id, "qa_score": result.qa_score, "mode": "sync"},
    )
    return result


@router.post(
    "/onboarding/generate-website-async",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Generate tenant website in background",
)
async def generate_website_async(
    payload: WebsiteBuildRequest,
    _mongo_uri: str = Depends(get_current_mongo_uri),
    auth_context: dict = Depends(require_write_access),
    runtime: JobRuntime = Depends(get_job_runtime),
    queue: JobQueue = Depends(get_job_queue),
    usage: UsageService = Depends(get_usage_service),
) -> JobAccepted:
    requested_tenant = _resolve_tenant_for_website(auth_context, payload.tenant_id)
    await usage.ensure_capacity(
        tenant_id=requested_tenant,
        metric=UsageService.METRIC_WEBSITE_GENERATIONS,
        units=1,
    )
    job = await runtime.create_job(
        kind="website.generate",
        requested_by=str(auth_context.get("username") or "system"),
        tenant_id=requested_tenant,
        payload={"tenant_id": requested_tenant},
    )

    await queue.enqueue(
        kind="website.generate",
        job_id=job.job_id,
        payload={
            "tenant_id": requested_tenant,
            "user_message": payload.user_message,
            "requested_by": str(auth_context.get("username") or "system"),
            "role": str(auth_context.get("role") or ""),
        },
    )
    return JobAccepted(
        job_id=job.job_id,
        status=job.status,
        kind=job.kind,
        tenant_id=job.tenant_id,
        message="Website generation queued. Track via /api/jobs/{job_id}.",
    )


@router.get(
    "/onboarding/website/latest",
    response_model=WebsiteBuildPreview,
    summary="Get latest generated website for a tenant",
    description=(
        "Returns the latest generated website build payload from tenant collection "
        "'generated_websites' so frontend can preview pages."
    ),
)
async def latest_website_build(
    tenant_id: str | None = Query(None, description="Tenant DB id"),
    build_id: str | None = Query(None, description="Specific generated website build id"),
    _mongo_uri: str = Depends(get_current_mongo_uri),
    auth_context: dict = Depends(get_current_auth_context),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> WebsiteBuildPreview:
    requested_tenant = _resolve_tenant_for_website(auth_context, tenant_id)

    tenant_db = client[requested_tenant]
    if build_id:
        try:
            build_oid = ObjectId(build_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail="Website build not found.") from exc
        doc = await tenant_db["generated_websites"].find_one({"_id": build_oid})
    else:
        doc = await tenant_db["generated_websites"].find_one(sort=[("created_at", -1)])
    if not doc:
        raise HTTPException(status_code=404, detail="No generated website found for this tenant yet.")

    website_payload = doc.get("website") if isinstance(doc.get("website"), dict) else {}
    pages = website_payload.get("pages") if isinstance(website_payload.get("pages"), list) else []
    qa_report = website_payload.get("qa_report") if isinstance(website_payload.get("qa_report"), dict) else {}
    qa_score_raw = qa_report.get("score", 0)
    qa_score = int(qa_score_raw) if isinstance(qa_score_raw, (int, float)) else 0

    return WebsiteBuildPreview(
        build_id=str(doc.get("_id")),
        tenant_id=requested_tenant,
        company_name=str(doc.get("company_name") or ""),
        created_at=doc.get("created_at"),
        updated_at=doc.get("updated_at"),
        qa_status=str(website_payload.get("qa_status") or "unknown"),
        qa_score=qa_score,
        pages_generated=len(pages),
        input_prompt=str(doc.get("input_prompt") or ""),
        website=website_payload,
    )


@router.get(
    "/onboarding/website/deployments",
    response_model=list[WebsiteDeploymentItem],
    summary="List website deployment history for a tenant",
)
async def list_website_deployments(
    tenant_id: str | None = Query(None, description="Tenant DB id"),
    limit: int = Query(20, ge=1, le=100),
    _mongo_uri: str = Depends(get_current_mongo_uri),
    auth_context: dict = Depends(get_current_auth_context),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> list[WebsiteDeploymentItem]:
    requested_tenant = _resolve_tenant_for_website(auth_context, tenant_id)
    tenant_db = client[requested_tenant]

    docs = await (
        tenant_db["website_deployments"]
        .find({})
        .sort("created_at", -1)
        .limit(limit)
        .to_list(length=limit)
    )

    return [
        WebsiteDeploymentItem(
            deployment_id=str(doc.get("_id")),
            tenant_id=requested_tenant,
            build_id=str(doc.get("build_id") or ""),
            environment=str(doc.get("environment") or "staging"),
            status=str(doc.get("status") or "published"),
            preview_url=str(doc.get("preview_url") or ""),
            public_url=doc.get("public_url"),
            created_at=doc.get("created_at"),
            updated_at=doc.get("updated_at"),
            rolled_back_at=doc.get("rolled_back_at"),
            rollback_note=doc.get("rollback_note"),
            is_active=bool(doc.get("is_active")),
        )
        for doc in docs
    ]


@router.post(
    "/onboarding/website/publish",
    response_model=WebsitePublishResult,
    status_code=status.HTTP_201_CREATED,
    summary="Publish a generated website build",
)
async def publish_website(
    payload: WebsitePublishRequest,
    _mongo_uri: str = Depends(get_current_mongo_uri),
    auth_context: dict = Depends(require_write_access),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> WebsitePublishResult:
    requested_tenant = _resolve_tenant_for_website(auth_context, payload.tenant_id)
    tenant_db = client[requested_tenant]

    build_query: dict = {}
    if payload.build_id:
        try:
            build_query = {"_id": ObjectId(payload.build_id)}
        except Exception as exc:
            raise HTTPException(status_code=404, detail="Website build not found.") from exc

    build_doc = await (
        tenant_db["generated_websites"].find_one(build_query, sort=[("created_at", -1)])
        if build_query
        else tenant_db["generated_websites"].find_one(sort=[("created_at", -1)])
    )
    if not build_doc:
        raise HTTPException(status_code=404, detail="No generated website build found to publish.")

    build_id = str(build_doc.get("_id"))
    environment = (payload.environment or "staging").strip().lower()
    if environment not in {"staging", "production"}:
        raise HTTPException(status_code=422, detail="environment must be either 'staging' or 'production'")

    domain = str(payload.domain or "").strip()
    primary_domain = str(
        build_doc.get("primary_domain")
        or (build_doc.get("taxonomy") or {}).get("primary_domain")
        or ""
    ).strip()
    effective_domain = domain or primary_domain

    preview_url = f"/workspace/{requested_tenant}/website?build_id={build_id}"
    public_url = f"https://{effective_domain}" if effective_domain else None

    await tenant_db["website_deployments"].update_many(
        {"environment": environment, "is_active": True},
        {"$set": {"is_active": False, "updated_at": _now_iso()}},
    )

    now = _now_iso()
    deployment_doc = {
        "tenant_id": requested_tenant,
        "build_id": build_id,
        "environment": environment,
        "status": "published",
        "preview_url": preview_url,
        "public_url": public_url,
        "domain": effective_domain or None,
        "is_active": True,
        "created_by": auth_context.get("username"),
        "created_at": now,
        "updated_at": now,
    }
    inserted = await tenant_db["website_deployments"].insert_one(deployment_doc)
    deployment_id = str(inserted.inserted_id)

    await tenant_db["generated_websites"].update_one(
        {"_id": build_doc.get("_id")},
        {
            "$set": {
                "is_published": True,
                "published_at": now,
                "latest_deployment_id": deployment_id,
                "updated_at": now,
            }
        },
    )

    master_db = client[settings.MONGODB_DB]
    await master_db["onboarded_businesses"].update_one(
        {"tenant_id": requested_tenant},
        {
            "$set": {
                "website_latest_deployment_id": deployment_id,
                "website_published_at": now,
                "updated_at": now,
            }
        },
        upsert=True,
    )

    await write_audit_event(
        client=client,
        action="website.publish",
        actor=str(auth_context.get("username") or ""),
        role=str(auth_context.get("role") or ""),
        tenant_id=requested_tenant,
        resource_type="website_deployment",
        resource_id=deployment_id,
        metadata={"build_id": build_id, "environment": environment, "public_url": public_url},
    )

    return WebsitePublishResult(
        status="published",
        tenant_id=requested_tenant,
        deployment_id=deployment_id,
        build_id=build_id,
        environment=environment,
        preview_url=preview_url,
        public_url=public_url,
        message="Website build published successfully.",
    )


@router.post(
    "/onboarding/website/rollback",
    response_model=WebsiteRollbackResult,
    summary="Rollback active website deployment",
)
async def rollback_website(
    payload: WebsiteRollbackRequest,
    _mongo_uri: str = Depends(get_current_mongo_uri),
    auth_context: dict = Depends(require_write_access),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> WebsiteRollbackResult:
    requested_tenant = _resolve_tenant_for_website(auth_context, payload.tenant_id)
    tenant_db = client[requested_tenant]
    now = _now_iso()

    current_query: dict = {"is_active": True, "status": "published"}
    if payload.deployment_id:
        try:
            current_query["_id"] = ObjectId(payload.deployment_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail="Deployment not found.") from exc

    current = await tenant_db["website_deployments"].find_one(current_query, sort=[("created_at", -1)])
    if not current:
        raise HTTPException(status_code=404, detail="No active deployment found to rollback.")

    await tenant_db["website_deployments"].update_one(
        {"_id": current.get("_id")},
        {
            "$set": {
                "is_active": False,
                "status": "rolled_back",
                "rolled_back_at": now,
                "rollback_note": (payload.reason or "").strip() or "Rollback requested from workspace UI.",
                "updated_at": now,
            }
        },
    )

    previous = await tenant_db["website_deployments"].find_one(
        {
            "status": "published",
            "_id": {"$ne": current.get("_id")},
            "environment": current.get("environment"),
        },
        sort=[("created_at", -1)],
    )

    active_deployment_id: str | None = None
    if previous:
        await tenant_db["website_deployments"].update_one(
            {"_id": previous.get("_id")},
            {"$set": {"is_active": True, "updated_at": now}},
        )
        active_deployment_id = str(previous.get("_id"))

    master_db = client[settings.MONGODB_DB]
    await master_db["onboarded_businesses"].update_one(
        {"tenant_id": requested_tenant},
        {
            "$set": {
                "website_latest_deployment_id": active_deployment_id,
                "website_rolled_back_at": now,
                "updated_at": now,
            }
        },
        upsert=True,
    )

    await write_audit_event(
        client=client,
        action="website.rollback",
        actor=str(auth_context.get("username") or ""),
        role=str(auth_context.get("role") or ""),
        tenant_id=requested_tenant,
        resource_type="website_deployment",
        resource_id=str(current.get("_id")),
        metadata={
            "active_deployment_id": active_deployment_id,
            "reason": (payload.reason or "").strip() or "Rollback requested from workspace UI.",
        },
    )

    return WebsiteRollbackResult(
        status="rolled_back",
        tenant_id=requested_tenant,
        rolled_back_deployment_id=str(current.get("_id")),
        active_deployment_id=active_deployment_id,
        message=(
            "Rollback completed. "
            + (
                f"Deployment {active_deployment_id} is now active."
                if active_deployment_id
                else "No previous deployment available; please publish a new build."
            )
        ),
    )
