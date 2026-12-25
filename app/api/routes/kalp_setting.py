from fastapi import APIRouter, Depends, HTTPException, status
from app.core.security import SessionContext, get_current_session
from app.schemas.requests import VerticalCreate, VerticalUpdate
from app.services import kalp_setting_service

router = APIRouter()

@router.get("/verticals")
async def get_verticals(
    session: SessionContext = Depends(get_current_session)
):
    db_name = session.tenant_db_name or "default"
    verticals = await kalp_setting_service.get_verticals_list(db_name)
    return {"data": verticals, "success": True}

@router.get("/verticals/{vertical_id}")
async def get_vertical_by_id(
    vertical_id: str,
    session: SessionContext = Depends(get_current_session)
):
    db_name = session.tenant_db_name or "default"
    vertical = await kalp_setting_service.get_vertical_detail(db_name, vertical_id)
    if not vertical:
        raise HTTPException(status_code=404, detail="Vertical not found")
    return {"data": vertical, "success": True}

@router.post("/verticals")
async def create_vertical(
    vertical: VerticalCreate,
    session: SessionContext = Depends(get_current_session)
):
    db_name = session.tenant_db_name or "default"
    new_vertical = await kalp_setting_service.create_new_vertical(db_name, vertical)
    return {"data": new_vertical, "success": True}

@router.put("/verticals/{vertical_id}")
async def update_vertical(
    vertical_id: str,
    vertical: VerticalUpdate,
    session: SessionContext = Depends(get_current_session)
):
    db_name = session.tenant_db_name or "default"
    updated_vertical = await kalp_setting_service.update_vertical_setting(db_name, vertical_id, vertical)
    if not updated_vertical:
        raise HTTPException(status_code=404, detail="Vertical not found or update failed")
    return {"data": updated_vertical, "success": True}

@router.delete("/verticals/{vertical_id}")
async def delete_vertical(
    vertical_id: str,
    session: SessionContext = Depends(get_current_session)
):
    db_name = session.tenant_db_name or "default"
    deleted = await kalp_setting_service.delete_vertical_setting(db_name, vertical_id)
    if deleted:
        return {"success": True, "data": vertical_id}
    else:
        return {"success": False, "message": "Deletion failed"}
