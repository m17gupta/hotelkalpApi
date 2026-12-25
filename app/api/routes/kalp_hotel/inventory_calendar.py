from datetime import date
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError
from app.core.hotel_access import require_hotel_business
from app.core.security import SessionContext
from app.services.kalp_hotel.inventory_calendar import read_calendar, save_limit

router=APIRouter(prefix='/availability/calendar',tags=['Hotel inventory calendar'])
class InventoryLimit(BaseModel):
    room_type_id: str = Field(min_length=1,max_length=100)
    date: date
    remaining_limit: int | None = Field(default=None,ge=0,le=10000)
    is_blocked: bool = False
    revision: int = Field(ge=0)

@router.get('')
async def read(response: Response,start: date,days: int=Query(7,ge=1,le=31),session: SessionContext=Depends(require_hotel_business)):
    response.headers['Cache-Control']='private, no-store'
    try: return {'items':await read_calendar(session.tenant_db_name,start,days),'tenantId':session.tenant_id,'tenantSlug':session.tenant_slug}
    except PyMongoError: raise HTTPException(503,'Hotel inventory is temporarily unavailable.') from None

@router.put('')
async def save(payload: InventoryLimit,session: SessionContext=Depends(require_hotel_business)):
    try: return await save_limit(session.tenant_db_name,payload,session.user_id)
    except PyMongoError: raise HTTPException(503,'Hotel inventory could not be saved.') from None
