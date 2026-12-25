"""
routers/config_router.py
-------------------------
Config Router — serves hierarchical taxonomy data to the Business Setup Node.

Endpoints:
    GET /api/config/industries                  ← backward compat (level 1 only)
    GET /api/config/categories?type=&parent_id= ← cascading multi-level endpoint

The categories endpoint is PUBLIC (no JWT) so the canvas can fetch options
before the user authenticates.
"""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.modules.ai_dashboard.core.database import get_database
from app.modules.ai_dashboard.schemas.onboarding import CategoryItem, BusinessDataResponse
from app.modules.ai_dashboard.services.config_service import ConfigService

router = APIRouter(prefix="/api/config", tags=["Config"])

# ── Valid taxonomy levels ─────────────────────────────────────────────────────
_VALID_TYPES = {"industry", "business_type", "product_category"}


def get_config_service(db: AsyncIOMotorDatabase = Depends(get_database)) -> ConfigService:
    """DI factory: creates a ConfigService with the master DB injected."""
    return ConfigService(db)


# ─────────────────────────────────────────────────────────────────────────────
# Backward-compatible endpoint kept for old frontend imports
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/industries", response_model=List[CategoryItem])
async def list_industries(
    svc: ConfigService = Depends(get_config_service),
) -> List[CategoryItem]:
    """Returns top-level industries (Level 1). Public, no JWT required."""
    data = await svc.get_industries()
    return [CategoryItem(**item) for item in data]


# ─────────────────────────────────────────────────────────────────────────────
# NEW — Cascading categories endpoint
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/categories", response_model=List[CategoryItem])
async def list_categories(
    type: str = Query(
        ...,
        description="Taxonomy level: 'industry' | 'business_type' | 'product_category'",
        examples=["industry"],
    ),
    parent_id: Optional[str] = Query(
        None,
        description="ID of the parent item (required for levels 2 and 3)",
        examples=["ecommerce"],
    ),
    svc: ConfigService = Depends(get_config_service),
) -> List[CategoryItem]:
    """
    Generic cascading taxonomy endpoint.

    Examples:
        GET /api/config/categories?type=industry
            → all industries

        GET /api/config/categories?type=business_type&parent_id=ecommerce
            → business types for E-Commerce (Clothing, Electronics, …)

        GET /api/config/categories?type=product_category&parent_id=clothing
            → product categories for Clothing (Men's Wear, Women's Wear, …)

    Public — no JWT required (called before frontend user auth).
    """
    if type not in _VALID_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid type '{type}'. Must be one of: {sorted(_VALID_TYPES)}",
        )

    if type in {"business_type", "product_category"} and not parent_id:
        raise HTTPException(
            status_code=400,
            detail=f"'parent_id' is required when type='{type}'.",
        )

    data = await svc.get_categories(type, parent_id)
    return [CategoryItem(**item) for item in data]


# ─────────────────────────────────────────────────────────────────────────────
# NEW — Business Data endpoint for Logic Nodes
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/business-data", response_model=BusinessDataResponse)
async def get_business_data(
    business_type_id: str = Query(
        ...,
        description="ID of the selected business_type",
        examples=["6989a64e2c688a2e332257d7"],
    ),
    svc: ConfigService = Depends(get_config_service),
) -> BusinessDataResponse:
    """
    Returns all Attributes, Products, and Variants associated with a specific business type.
    Used by the frontend Logical Component nodes to dynamically visualize live database contents.
    """
    return await svc.get_business_data(business_type_id)
