from fastapi import APIRouter, Depends, HTTPException, Request, status
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session
from app.services.business_map_pages import after_hotel_place
from starlette.concurrency import run_in_threadpool
from app.schemas.kalp_hotel.nearby_places import CreateNearbyPlaceRequest, UpdateNearbyPlaceRequest, NearbyPlaceOrderRequest
from app.services.kalp_hotel import nearby_places as service

def write_role(request: Request, session=Depends(get_current_session)):
    if request.method not in {'GET', 'HEAD', 'OPTIONS'} and (session.role in {'tenant_staff','staff','hotel_frontdesk','hotel_housekeeping','customer','guest'} or getattr(session, 'role_context_role', None)):
        raise HTTPException(403, 'A business administrator must manage nearby places.')


router = APIRouter(prefix="/nearby-places", tags=["kalp-hotel - Nearby Places"], dependencies=[Depends(write_role)])


@router.get("")
async def list_all(session: SessionContext = Depends(get_current_session)):
    try:
        db_name = session.tenant_db_name
        return await service.snapshot(db_name)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create(
    payload: CreateNearbyPlaceRequest,
    session: SessionContext = Depends(get_current_session),
    db=Depends(get_db_session),
):
    place = await service.create(session.tenant_db_name, payload.model_dump())
    return {**place, "mapPage": await run_in_threadpool(after_hotel_place, db, session)}


@router.put("")
async def update(
    payload: UpdateNearbyPlaceRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        data = {k: v for k, v in payload.model_dump(exclude={"id"}).items() if v is not None}
        result = await service.update(db_name, payload.id, data)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nearby place not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.delete("")
async def delete(
    id: str,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        ok = await service.delete(db_name, id)
        if not ok:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nearby place not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put('/order')
async def reorder(payload: NearbyPlaceOrderRequest, session: SessionContext = Depends(get_current_session)):
    return await service.reorder(session.tenant_db_name, payload.ids, payload.expectedRevision)


@router.get("/{id}")
async def get_by_id(
    id: str,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        result = await service.get_by_id(db_name, id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nearby place not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("/{id}")
async def update_by_id(
    id: str,
    payload: UpdateNearbyPlaceRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        data = {k: v for k, v in payload.model_dump(exclude={"id"}).items() if v is not None}
        result = await service.update(db_name, id, data)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nearby place not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.delete("/{id}")
async def delete_by_id(
    id: str,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        ok = await service.delete(db_name, id)
        if not ok:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nearby place not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

