"""
schemas/onboarding.py
---------------------
Pydantic v2 models for the Visual Business Onboarding pipeline.

Incoming:  ReactFlowPayload   — the raw JSON the frontend Canvas sends.
Outgoing:  OnboardingResult   — what the API returns after provisioning.
Internal:  NewBusinessProfile  — the clean data extracted by GraphParserService.
           CategoryItem        — response shape for /api/config/categories.
"""

from __future__ import annotations

from typing import Any, List, Optional
from pydantic import BaseModel, EmailStr, Field


# ─────────────────────────────────────────────────────────────────────────────
# Config API
# ─────────────────────────────────────────────────────────────────────────────

class CategoryItem(BaseModel):
    """
    Generic response item for GET /api/config/categories.
    Covers all three taxonomy levels: industry, business_type, product_category.
    """
    id: str
    label: str
    icon: str = ""
    parent_id: Optional[str] = None   # None for top-level industries


class BusinessDataItem(BaseModel):
    """A generic item (Attribute/Product/Variant) for the Business Logic node."""
    id: str
    label: str
    icon: str = ""
    price: str = ""
    stock: int = 0


class BusinessDataResponse(BaseModel):
    """Returned by GET /api/config/business-data"""
    attributes: List[BusinessDataItem] = Field(default_factory=list)
    products: List[BusinessDataItem] = Field(default_factory=list)
    variants: List[BusinessDataItem] = Field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
# React Flow primitives
# ─────────────────────────────────────────────────────────────────────────────

class NodePosition(BaseModel):
    x: float = 0
    y: float = 0


class ReactFlowNode(BaseModel):
    """Represents a single node on the React Flow canvas."""
    id: str
    type: str
    position: NodePosition = Field(default_factory=NodePosition)
    # All user inputs live here — keys vary per node type
    data: dict[str, Any] = Field(default_factory=dict)


class ReactFlowEdge(BaseModel):
    """Represents a connection between two nodes."""
    id: str
    source: str
    target: str
    sourceHandle: Optional[str] = None
    targetHandle: Optional[str] = None
    type: Optional[str] = None
    animated: Optional[bool] = None


class ReactFlowPayload(BaseModel):
    """
    The full graph payload sent by the frontend when the user clicks
    'CREATE BUSINESS'.

    Example (Postman / curl):
    {
      "nodes": [
        { "id": "n1", "type": "businessSetupNode", "position": {"x":0,"y":0},
          "data": {
            "industry": "ecommerce",
            "business_type": "clothing",
            "product_category": "mens_wear",
            "primaryDomain": "www.demo.com"
          }
        },
        { "id": "n2", "type": "accountDetailsNode", "position": {"x":300,"y":0},
          "data": { "admin_name": "Alice", "admin_email": "alice@demo.com",
                    "admin_password": "secret123", "company_name": "Demo Inc" }
        },
        { "id": "n3", "type": "brandingNode", "position": {"x":600,"y":0},
          "data": { "primary_color": "#6366f1", "accent_color": "#ec4899" }
        }
      ],
      "edges": [...]
    }
    """
    nodes: list[ReactFlowNode]
    edges: list[ReactFlowEdge] = Field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
# Internal consolidated profile (output of GraphParserService)
# ─────────────────────────────────────────────────────────────────────────────

class NewBusinessProfile(BaseModel):
    """
    Clean, validated business data extracted from the React Flow graph.
    Produced by GraphParserService; consumed by TenantProvisioningService.

    Taxonomy hierarchy: industry → business_type → product_category
    The deeper levels are optional to gracefully handle partial completion.
    """
    # ── From businessSetupNode ────────────────────────────────────────────────
    industry: str
    business_type: Optional[str] = None        # Level 2 — e.g. "clothing"
    product_category: Optional[str] = None     # Level 3 — e.g. "mens_wear"
    primary_domain: str = ""

    # ── From accountDetailsNode ───────────────────────────────────────────────
    company_name: str
    admin_name: str
    admin_email: EmailStr
    admin_password: str      # raw; hashed inside TenantProvisioningService

    # ── From brandingNode ─────────────────────────────────────────────────────
    primary_color: str = "#6366f1"
    accent_color: str = "#ec4899"


# ─────────────────────────────────────────────────────────────────────────────
# API response
# ─────────────────────────────────────────────────────────────────────────────

class OnboardingResult(BaseModel):
    """Returned to the frontend after a successful onboarding execution."""
    status: str                      # e.g. "provisioned"
    tenant_id: str                   # e.g. "demo_inc_db"
    admin_email: str
    message: str
    collections_created: list[str]
    master_record_id: Optional[str] = None
    taxonomy: dict[str, Any] = Field(default_factory=dict)   # full hierarchy for AI agents
    business_portal_url: Optional[str] = None
    business_workspace_url: Optional[str] = None


class WebsiteBuildRequest(BaseModel):
    """Request payload to generate a website for an onboarded tenant."""
    tenant_id: str
    user_message: Optional[str] = None


class WebsiteBuildResult(BaseModel):
    """Summary returned after a tenant website has been generated and stored."""
    status: str
    tenant_id: str
    build_id: str
    pages_generated: int = 0
    qa_status: str = "unknown"
    qa_score: int = 0
    message: str


class WebsiteBuildPreview(BaseModel):
    """Latest generated website payload for tenant preview in frontend."""
    build_id: str
    tenant_id: str
    company_name: str = ""
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    qa_status: str = "unknown"
    qa_score: int = 0
    pages_generated: int = 0
    input_prompt: str = ""
    website: dict[str, Any] = Field(default_factory=dict)


class WebsitePublishRequest(BaseModel):
    """Request to publish a generated website build."""
    tenant_id: str
    build_id: Optional[str] = None
    environment: str = "staging"
    domain: Optional[str] = None


class WebsitePublishResult(BaseModel):
    """Publish response for website deployments."""
    status: str
    tenant_id: str
    deployment_id: str
    build_id: str
    environment: str
    preview_url: str
    public_url: Optional[str] = None
    message: str


class WebsiteDeploymentItem(BaseModel):
    """Single deployment record."""
    deployment_id: str
    tenant_id: str
    build_id: str
    environment: str
    status: str
    preview_url: str
    public_url: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    rolled_back_at: Optional[str] = None
    rollback_note: Optional[str] = None
    is_active: bool = False


class WebsiteRollbackRequest(BaseModel):
    """Request to rollback a deployment."""
    tenant_id: str
    deployment_id: Optional[str] = None
    reason: Optional[str] = None


class WebsiteRollbackResult(BaseModel):
    """Rollback result payload."""
    status: str
    tenant_id: str
    rolled_back_deployment_id: str
    active_deployment_id: Optional[str] = None
    message: str


# ─────────────────────────────────────────────────────────────────────────────
# Simple Onboarding API (Ported from kalpzero)
# ─────────────────────────────────────────────────────────────────────────────

class OnboardingBrandInput(BaseModel):
    primary_color: str = "#00f0ff"
    accent_color: str = "#8b5cf6"
    background_color: str = "#030712"


class OnboardingPublicProfileInput(BaseModel):
    slug: Optional[str] = None
    subdomain: Optional[str] = None
    primary_domain: Optional[str] = None
    canonical_domain: Optional[str] = None
    headline: Optional[str] = None
    summary: Optional[str] = None
    visibility: str = "public"
    claim_status: str = "free_unclaimed"


class OnboardingAiRuntimeInput(BaseModel):
    default_model: str = "gpt-4o-mini"
    fallback_models: List[str] = Field(default_factory=list)
    temperature: float = 0.4
    managed_connector_enabled: bool = True
    byok_connector_enabled: bool = False


class OnboardingBusinessInput(BaseModel):
    tenant_key: str
    business_name: str
    owner_email: EmailStr
    owner_display_name: str
    owner_password: str
    account_type: str = "business"
    provisioning_mode: str = "full_tenant"
    subscription_level: str = "starter"
    industry: Optional[str] = None
    business_type: Optional[str] = None
    product_category: Optional[str] = None
    business_contexts: List[str] = Field(default_factory=list)
    primary_domain: Optional[str] = None
    language_code: str = "en"
    primary_language: Optional[str] = None
    languages: List[str] = Field(default_factory=list)
    country_code: str = "IN"
    timezone: str = "Asia/Kolkata"
    primary_currency: Optional[str] = None
    currencies: List[str] = Field(default_factory=list)
    enabled_module_keys: List[str] = Field(
        default_factory=lambda: ["website", "branding", "blog", "media", "kalpbodh"]
    )
    enabled_feature_keys: List[str] = Field(default_factory=list)
    enabled_option_keys: List[str] = Field(default_factory=list)
    enabled_plugin_keys: List[str] = Field(default_factory=list)
    brand: OnboardingBrandInput = Field(default_factory=OnboardingBrandInput)
    public_profile: OnboardingPublicProfileInput = Field(default_factory=OnboardingPublicProfileInput)
    ai_runtime: OnboardingAiRuntimeInput = Field(default_factory=OnboardingAiRuntimeInput)


class OnboardingBusinessResultSimple(BaseModel):
    status: str
    tenant_id: str
    tenant_key: str
    owner_user_id: str
    workspace_url: str
    login_url: str
    public_slug: str
    enabled_module_keys: List[str] = Field(default_factory=list)
    collections_created: List[str] = Field(default_factory=list)


class MetaDto(BaseModel):
    request_id: str
    tenant_id: str
    scope_type: str
    generated_at: str


class OnboardingBusinessEnvelope(BaseModel):
    data: OnboardingBusinessResultSimple
    meta: MetaDto
