from fastapi import APIRouter, Depends, Query, HTTPException
from typing import List
from app.modules.ai_dashboard.models.schemas import KalptreeItem
from app.modules.ai_dashboard.services.kalptree_service import KalptreeService
from app.modules.ai_dashboard.services.auth_service import AuthService

router = APIRouter(prefix="/kalptree", tags=["Kalptree Data"])
auth_service = AuthService()

@router.get("", response_model=List[KalptreeItem])
async def get_kalptree_items(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    kalptree_service: KalptreeService = Depends(),
    current_admin: str = Depends(auth_service.get_current_admin)
):
    """Fetch a paginated list of Kalptree collections (Read-Only)"""
    return await kalptree_service.get_all_items(skip=skip, limit=limit)

@router.get("/{item_id}", response_model=KalptreeItem)
async def get_kalptree_item(
    item_id: str,
    kalptree_service: KalptreeService = Depends(),
    current_admin: str = Depends(auth_service.get_current_admin)
):
    """Fetch a specific item by its BSON ObjectId (Read-Only)"""
    item = await kalptree_service.get_item_by_id(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item
