from fastapi import APIRouter, Depends, HTTPException, status
from app.core.security import SessionContext, get_current_session
from app.schemas.kalp_hotel.lost_found import CreateLostFoundRequest, UpdateLostFoundRequest
from app.services.kalp_hotel import lost_found as service

router = APIRouter(prefix="/lost-found", tags=["kalp-hotel - Lost & Found"])


@router.get("")
async def list_all(session: SessionContext = Depends(get_current_session)):
    try:
        db_name = session.tenant_db_name
        return {"items": await service.list_all(db_name)}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create(
    payload: CreateLostFoundRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        return await service.create(db_name, payload.model_dump())
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("")
async def update(
    payload: UpdateLostFoundRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        data = {k: v for k, v in payload.model_dump(exclude={"id"}).items() if v is not None}
        result = await service.update(db_name, payload.id, data)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lost & found record not found")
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
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lost & found record not found")
        return {"deleted": True}
    except HTTPException:
        raise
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
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lost & found record not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("/{id}")
async def update_by_id(
    id: str,
    payload: UpdateLostFoundRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        data = {k: v for k, v in payload.model_dump(exclude={"id"}).items() if v is not None}
        result = await service.update(db_name, id, data)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lost & found record not found")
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
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lost & found record not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

