from sqlalchemy.orm import Session
from app.db.session import get_db_session
from app.services.kalp_hotel.task_assignment import prepare
from fastapi import APIRouter, Depends, HTTPException, Query, status
from app.core.security import SessionContext, get_current_session
from app.schemas.kalp_hotel.housekeeping import CreateHousekeepingRequest, UpdateHousekeepingRequest
from app.services.kalp_hotel import housekeeping as service

router = APIRouter(prefix="/housekeeping", tags=["kalp-hotel - Housekeeping"])


@router.get("")
async def list_all(session: SessionContext = Depends(get_current_session)):
    try:
        db_name = session.tenant_db_name
        return {"items": await service.list_all(db_name)}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get("/{id}")
async def get_by_id(
    id: str,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        result = await service.get_by_id(db_name, id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Housekeeping record not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create(
    payload: CreateHousekeepingRequest,
    db: Session = Depends(get_db_session),
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        return await service.create(db_name, prepare(db, session, payload.model_dump()), actor_id=session.user_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("")
async def update(
    payload: UpdateHousekeepingRequest,
    db: Session = Depends(get_db_session),
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        data = {k: v for k, v in payload.model_dump(exclude={"id"}).items() if v is not None}
        data = prepare(db, session, data, await service.get_by_id(db_name, payload.id))
        result = await service.update(db_name, payload.id, data, actor_id=session.user_id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Housekeeping record not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("/{id}")
async def update_by_id(
    id: str,
    payload: UpdateHousekeepingRequest,
    db: Session = Depends(get_db_session),
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        data = {k: v for k, v in payload.model_dump(exclude={"id"}).items() if v is not None}
        data = prepare(db, session, data, await service.get_by_id(db_name, id))
        result = await service.update(db_name, id, data, actor_id=session.user_id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Housekeeping record not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.delete("")
async def delete(
    room_number: str | None = Query(None),
    floor: int | None = Query(None),
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        if room_number:
            ok = await service.delete_by_room_number(db_name, room_number)
        elif floor is not None:
            ok = await service.delete_by_floor(db_name, floor)
        else:
            raise HTTPException(status_code=400, detail="Provide roomNumber or floor")
        if not ok:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Housekeeping record(s) not found")
        return {"deleted": True}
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
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Housekeeping record not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
