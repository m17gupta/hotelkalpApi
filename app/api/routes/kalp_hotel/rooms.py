from datetime import date
from typing import Literal
from pymongo.errors import PyMongoError
from app.schemas.kalp_hotel.room_removal import RoomRemoval
from app.services.kalp_hotel import room_removal
from app.core.hotel_admin import require_hotel_admin
from fastapi import APIRouter, Depends, HTTPException, status
from app.core.security import SessionContext, get_current_session
from app.core.authz import require_permission
from app.schemas.kalp_hotel.rooms import CreateRoomRequest, UpdateRoomRequest
from app.services.kalp_hotel import rooms as service

router = APIRouter(prefix="/rooms", tags=["kalp-hotel - Rooms"])

def removal_access(session):
    require_hotel_admin(session)
    if not {'hotel.reservations.read','hotel.reservations.manage','hotel.finance.read'}.issubset(session.permissions):
        raise HTTPException(403,'Room removal review needs booking management and invoice read permissions.')

@router.get('/{id}/removal-preview')
async def removal_preview(id:str,action:Literal['inactive','delete','transfer']='inactive',targetRoomId:str|None=None,session:SessionContext=Depends(require_permission('hotel.rooms.manage'))):
    removal_access(session)
    try:
        return (await room_removal.plan(session.tenant_db_name,id,action,targetRoomId))[0]
    except PyMongoError:
        raise HTTPException(503,'Linked records are temporarily unavailable. Reload this confirmation.') from None

@router.post('/{id}/removal')
async def remove_reviewed(id:str,payload:RoomRemoval,session:SessionContext=Depends(require_permission('hotel.rooms.manage'))):
    removal_access(session)
    try:
        return await room_removal.execute(session.tenant_db_name,id,payload,session.user_id)
    except PyMongoError:
        raise HTTPException(503,'The room action was not confirmed. Retry the same saved confirmation to check its outcome.') from None


@router.get("/amenity-capability")
async def amenity_capability(
    session: SessionContext = Depends(require_permission("hotel.rooms.read")),
):
    return {"supported": True, "field": "amenityIds", "scope": "individual-room", "version": 1}


@router.get("")
async def list_all(
    roomTypeId: str | None = None,
    checkIn: date | None = None,
    checkOut: date | None = None,
    session: SessionContext = Depends(require_permission("hotel.rooms.read")),
):
    try:
        db_name = session.tenant_db_name
        return {"items": await service.list_all(db_name, room_type_id=roomTypeId)}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get("/{id}")
async def get_by_id(
    id: str,
    session: SessionContext = Depends(require_permission("hotel.rooms.read")),
):
    try:
        db_name = session.tenant_db_name
        result = await service.get_by_id(db_name, id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create(
    payload: CreateRoomRequest,
    session: SessionContext = Depends(require_permission("hotel.rooms.manage")),
):
    try:
        db_name = session.tenant_db_name
        return await service.create(db_name, payload.model_dump(), actor_id=session.user_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("")
async def update(
    payload: UpdateRoomRequest,
    session: SessionContext = Depends(require_permission("hotel.rooms.manage")),
):
    try:
        db_name = session.tenant_db_name
        data = payload.model_dump(exclude={"id"}, exclude_unset=True)
        data = {k: v for k, v in data.items() if v is not None or k in {"size", "size_override", "max_occupancy_override"}}
        result = await service.update(db_name, payload.id, data, actor_id=session.user_id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("/{id}")
async def update_by_id(
    id: str,
    payload: UpdateRoomRequest,
    session: SessionContext = Depends(require_permission("hotel.rooms.manage")),
):
    try:
        db_name = session.tenant_db_name
        data = payload.model_dump(exclude={"id"}, exclude_unset=True)
        data = {k: v for k, v in data.items() if v is not None or k in {"size", "size_override", "max_occupancy_override"}}
        result = await service.update(db_name, id, data, actor_id=session.user_id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.delete("")
async def delete(
    id: str | None = None,
    floor: str | None = None,
    session: SessionContext = Depends(require_permission("hotel.rooms.manage")),
):
    try:
        db_name = session.tenant_db_name
        if id:
            deleted = await service.delete(db_name, id)
            if not deleted:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")
            return {"deleted": True}
        if floor:
            count = await service.delete_by_floor(db_name, floor)
            return {"deleted_count": count}
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Provide id or floor query parameter")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post('/{id}/retire')
async def retire_room(id:str,session:SessionContext=Depends(require_permission('hotel.rooms.manage'))):
    return await service.retire(session.tenant_db_name,id)

@router.delete("/{id}")
async def delete_by_id(
    id: str,
    session: SessionContext = Depends(require_permission('hotel.rooms.manage')),
):
    try:
        db_name = session.tenant_db_name
        ok = await service.delete(db_name, id)
        if not ok:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
