from fastapi import APIRouter, Depends, HTTPException, status, Response
from pydantic import BaseModel, ConfigDict, StrictBool, Field
from typing import Literal
from app.core.hotel_access import require_hotel_business
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.core.security import SessionContext, get_current_session
from app.schemas.kalp_hotel.hotel_settings import HotelSettingsResponse, UpdateHotelSettingsRequest, HotelConfigurationError
from app.services.kalp_hotel import hotel_settings as service, business_features as features

router = APIRouter(prefix="/hotel-settings", tags=["kalp-hotel - Hotel Settings"])
LOCALE_ERRORS = {409: {"model": HotelConfigurationError}, 503: {"model": HotelConfigurationError}}


class HotelAmenitiesUpdate(BaseModel):
    model_config=ConfigDict(extra='forbid')
    selected:list[str]=Field(max_length=250)
    revision:int=Field(ge=0)


@router.get('/amenities')
async def get_amenities(kind:Literal['hotel','room']='hotel',session:SessionContext=Depends(require_hotel_business)):
    from app.services.kalp_hotel.amenity_options import selection
    return await selection(session.tenant_db_name,kind)


@router.put('/amenities')
async def save_amenities(payload:HotelAmenitiesUpdate,kind:Literal['hotel','room']='hotel',session:SessionContext=Depends(require_hotel_business)):
    from app.services.kalp_hotel.amenity_options import validate
    async with inventory_lock(session.tenant_db_name):
        settings=await service.get_first(session.tenant_db_name) or {}
        revision_key='roomAmenitiesRevision' if kind=='room' else 'amenitiesRevision'
        selected_key='roomAmenityIds' if kind=='room' else 'amenityIds'
        if payload.revision!=settings.get(revision_key,0):raise HTTPException(409,'Amenities changed. Reload before saving.')
        selected=await validate(session.tenant_db_name,payload.selected,settings.get(selected_key,[]),kind=kind)
        await service.upsert(session.tenant_db_name, {selected_key:selected,revision_key:payload.revision+1})
    return {'selected':selected,'revision':payload.revision+1}


@router.get('/room-types')
async def get_room_type_options(session: SessionContext = Depends(require_hotel_business)):
    from app.services.kalp_hotel.room_type_options import snapshot
    return await snapshot(session.tenant_db_name)


@router.put('/room-types')
async def save_room_type_options(payload: HotelAmenitiesUpdate, session: SessionContext = Depends(require_hotel_business)):
    from app.services.kalp_hotel.room_type_options import save
    return await save(session.tenant_db_name, payload.selected, payload.revision, session.user_id)


class FloorSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    expectedEnabled: StrictBool


@router.get("/floors")
async def get_floor_settings(response: Response, session: SessionContext = Depends(require_hotel_business)):
    settings = await service.get_first(session.tenant_db_name)
    response.headers["Cache-Control"] = "private, no-store"
    return {"supported": True, "enabled": await features.enabled(session.tenant_db_name, "floors")}


@router.put("/floors")
async def update_floor_settings(payload: FloorSettingsUpdate, response: Response,
                                session: SessionContext = Depends(require_hotel_business)):
    features.require_manager(session)
    # Compatibility endpoint uses the same business-wide switch authority.
    async with inventory_lock(session.tenant_db_name):
        settings = await service.get_first(session.tenant_db_name)
        current = await features.enabled(session.tenant_db_name, "floors")
        if current != payload.expectedEnabled:
            raise HTTPException(409, "Floor settings changed. Reload before saving.")
        state = await features.snapshot(session.tenant_db_name)
        saved = await features.save(session.tenant_db_name, "floors", payload.enabled, state["revision"], session.user_id)
    response.headers["Cache-Control"] = "private, no-store"
    return {"supported": True, "enabled": saved["flags"]["floors"]}


@router.get("", response_model=HotelSettingsResponse | None, responses=LOCALE_ERRORS)
async def get_settings(session: SessionContext = Depends(get_current_session)):
    try:
        db_name = session.tenant_db_name
        result = await service.get_first(db_name)
        if result: result["useFloors"] = await features.enabled(db_name, "floors")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("", response_model=HotelSettingsResponse, responses=LOCALE_ERRORS)
async def create_settings(
    payload: UpdateHotelSettingsRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        update_data = payload.to_update_dict()
        return await service.create(db_name, update_data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("", response_model=HotelSettingsResponse, responses=LOCALE_ERRORS)
async def upsert_settings(
    payload: UpdateHotelSettingsRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        update_data = payload.to_update_dict()
        return await service.upsert(db_name, update_data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.delete("")
async def delete_settings(
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        return await service.delete(db_name)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
