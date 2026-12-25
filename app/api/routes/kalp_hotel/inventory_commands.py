from app.api.routes.kalp_hotel.command_contract import HotelCommandRoute
from fastapi import APIRouter, Depends, Query
from app.core.security import get_current_session
from app.schemas.kalp_hotel.inventory_commands import FloorCreate, FloorUpdate, FloorReconcile, RoomRange, RoomRangeSave, FloorCatalog, FloorSaved, RangePreview, RangeSaved, RangeNotReceived
from app.services.kalp_hotel import floors, room_ranges

router = APIRouter(route_class=HotelCommandRoute, tags=['Hotel inventory commands v1'])


@router.get('/floors', response_model=FloorCatalog)
async def list_floors(session=Depends(get_current_session)):
    return await floors.snapshot(session.tenant_db_name)


@router.post('/floors', status_code=201, response_model=FloorSaved)
async def create_floor(payload: FloorCreate, session=Depends(get_current_session)):
    return await floors.create(session.tenant_db_name, payload, session.user_id)


@router.put('/floors/{identity}', response_model=FloorSaved)
async def update_floor(identity: str, payload: FloorUpdate, session=Depends(get_current_session)):
    return await floors.update(session.tenant_db_name, identity, payload, session.user_id)


@router.post('/floors/reconcile', response_model=FloorCatalog)
async def reconcile_floors(payload: FloorReconcile, session=Depends(get_current_session)):
    return await floors.reconcile(session.tenant_db_name, payload.revision, session.user_id)


@router.post('/rooms/range/preview', response_model=RangePreview)
async def range_preview(payload: RoomRange, session=Depends(get_current_session)):
    result, _ = await room_ranges.plan(session.tenant_db_name, payload)
    return result


@router.post('/rooms/range', response_model=RangeSaved)
async def range_save(payload: RoomRangeSave, session=Depends(get_current_session)):
    return await room_ranges.save(session.tenant_db_name, payload, session.user_id)


@router.get('/rooms/range/status', response_model=RangeSaved | RangeNotReceived)
async def range_status(request_key: str = Query(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$'), session=Depends(get_current_session)):
    return await room_ranges.status(session.tenant_db_name, session.user_id, request_key)


@router.get("/rooms/integrity")
async def inventory_integrity(session=Depends(get_current_session)):
    from app.services.kalp_hotel.inventory_integrity import inspect
    return await inspect(session.tenant_db_name)


@router.get("/rooms/capabilities")
async def inventory_capabilities(session=Depends(get_current_session)):
    return {"contractVersion":"hotel.inventory.v1", "floorCatalog":True, "fixedRangeUpsert":True, "rangeRequiresTransactions":True, "maxRangeCount":50}
