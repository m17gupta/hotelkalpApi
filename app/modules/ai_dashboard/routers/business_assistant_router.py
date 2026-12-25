from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field

from app.modules.ai_dashboard.core.database import get_motor_client
from app.modules.ai_dashboard.services.auth_service import get_current_auth_context

router = APIRouter(prefix="/api/business-assistant", tags=["Business Assistant"])


class AssistantQueryRequest(BaseModel):
    query: str = Field(..., min_length=2, max_length=4000)
    tenant_id: Optional[str] = None


class AssistantQueryResponse(BaseModel):
    tenant_id: str
    answer: str
    suggestions: List[str] = Field(default_factory=list)
    context: Dict[str, Any] = Field(default_factory=dict)


def _resolve_tenant_id(requested_tenant: Optional[str], auth_context: Dict[str, Any]) -> str:
    role = str(auth_context.get("role") or "").strip().lower()
    tenant_id = str(auth_context.get("tenant_id") or "").strip() or None

    if role in {"business_admin", "business_manager", "operator", "viewer"}:
        if requested_tenant and requested_tenant != tenant_id:
            raise HTTPException(status_code=403, detail="Cannot query assistant for another tenant")
        if not tenant_id:
            raise HTTPException(status_code=401, detail="Missing tenant context in token")
        return tenant_id

    # super admin can query any tenant but must specify one
    if requested_tenant and requested_tenant.strip():
        return requested_tenant.strip()

    raise HTTPException(status_code=422, detail="tenant_id is required for super admin assistant queries")


def _answer_for_query(query: str, company_name: str, context: Dict[str, Any]) -> tuple[str, List[str]]:
    q = query.strip().lower()
    memory_collections = context.get("collections_count", 0)
    website_builds = context.get("website_builds", 0)

    if any(k in q for k in ("agent", "train", "knowledge", "github", "memory")):
        return (
            (
                f"For {company_name}, start in the Knowledge module and connect a Knowledge block to an Agent node. "
                "Use GitHub Learn for repositories and Manual Knowledge for SOPs or FAQs. "
                "Track progress from the per-agent percentage and ChromaDB live bars before asking in Playground."
            ),
            [
                "Open Workspace -> Knowledge",
                "Connect Knowledge Node -> Agent Node -> ChromaDB",
                "Wait for progress to reach 100% before testing in Playground",
            ],
        )

    if any(k in q for k in ("database", "db", "collection", "schema", "table")):
        return (
            (
                f"Your tenant workspace currently has about {memory_collections} collections available. "
                "Use DB Visualizer to inspect schema links and orphan collections, then validate important documents in Collection Inspector."
            ),
            [
                "Open Workspace -> Database",
                "Run Auto Layout for schema graph readability",
                "Double-click a collection to inspect documents and indexes",
            ],
        )

    if any(k in q for k in ("website", "site", "landing", "page", "brand")):
        return (
            (
                f"{company_name} has {website_builds} generated website build(s) stored so far. "
                "Use the website generation action after onboarding updates, then review QA score before publishing."
            ),
            [
                "Generate website after updating branding/taxonomy",
                "Check QA status and score",
                "Keep latest build_id for deployment handoff",
            ],
        )

    if any(k in q for k in ("login", "team", "user", "access", "permission", "role")):
        return (
            (
                "Use one business-admin owner account for governance, then create team users with scoped roles. "
                "Keep write access limited to trusted operators and rotate credentials on role changes."
            ),
            [
                "Business admin owns provisioning and AI training controls",
                "Give viewer-only access for analytics users",
                "Rotate admin password every 60-90 days",
            ],
        )

    return (
        (
            f"I can help you operate {company_name}: AI training, database management, website generation, and role access. "
            "Ask me a specific task, for example: 'How do I train a support agent from GitHub?'"
        ),
        [
            "How to train agents from docs/GitHub",
            "How to verify DB schema and data quality",
            "How to regenerate website safely",
        ],
    )


@router.post("/query", response_model=AssistantQueryResponse)
async def query_business_assistant(
    payload: AssistantQueryRequest,
    auth_context: Dict[str, Any] = Depends(get_current_auth_context),
    client: AsyncIOMotorClient = Depends(get_motor_client),
) -> AssistantQueryResponse:
    tenant_id = _resolve_tenant_id(payload.tenant_id, auth_context)
    tenant_db = client[tenant_id]

    business_info = await tenant_db["business_info"].find_one(sort=[("onboarded_at", -1)])
    company_name = str((business_info or {}).get("company_name") or tenant_id)
    website_builds = await tenant_db["generated_websites"].count_documents({})
    collections = await tenant_db.list_collection_names()

    context = {
        "company_name": company_name,
        "tenant_id": tenant_id,
        "collections_count": len(collections),
        "website_builds": website_builds,
        "taxonomy": (business_info or {}).get("taxonomy") or {},
    }

    answer, suggestions = _answer_for_query(payload.query, company_name, context)
    return AssistantQueryResponse(
        tenant_id=tenant_id,
        answer=answer,
        suggestions=suggestions,
        context=context,
    )
