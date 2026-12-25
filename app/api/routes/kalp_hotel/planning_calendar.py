from datetime import date
from decimal import Decimal
from typing import Literal
from fastapi import APIRouter, Depends, Response, Header, HTTPException, Query
from pymongo.errors import PyMongoError
from app.core.hotel_admin import is_hotel_admin
from pydantic import BaseModel, ConfigDict, Field, HttpUrl
from app.core.hotel_access import require_hotel_business
from app.services.kalp_hotel import planning_calendar as service
from app.api.routes.ai_connections import service as ai_service
from app.schemas.ai_connections import JobCreate
from app.services.kalp_hotel import calendar_research
from starlette.concurrency import run_in_threadpool
from fastapi.routing import APIRoute

class CalendarRoute(APIRoute):
    def get_route_handler(self):
        handler=super().get_route_handler()
        async def guarded(request):
            try: return await handler(request)
            except PyMongoError:
                message='Hotel data is temporarily unavailable. Retry this calendar section.' if request.method=='GET' else 'Save confirmation was not received. Refresh before retrying the same change.'
                raise HTTPException(503,message) from None
        return guarded

router=APIRouter(prefix='/pricing-rules/planner',tags=['Hotel planning calendar'],route_class=CalendarRoute)
class RateWrite(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    room_type_id:str=Field(min_length=1,max_length=100)
    date:date
    currency:str=Field(pattern=r'^[A-Z]{3}$')
    rate:Decimal|None=Field(default=None,gt=0,le=100000000,max_digits=11,decimal_places=2)
    label:str=Field(default='',max_length=120)
    revision:int=Field(ge=0)
    extra_person_price:Decimal|None=Field(default=None,ge=0,le=100000000,max_digits=11,decimal_places=2)
class NoteWrite(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    id:str=Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')
    date:date
    title:str=Field(min_length=1,max_length=120)
    note:str=Field(default='',max_length=1000)
    pinned:bool=True
    active:bool=True
    kind:Literal['note','event']='note'
    source_url:HttpUrl|None=None
    revision:int=Field(ge=0)

@router.get('')
async def read(start:date,response:Response,session=Depends(require_hotel_business)):
    response.headers['Cache-Control']='private, no-store'
    try:
        result = await service.read(session.tenant_db_name,start)
    except PyMongoError:
        raise HTTPException(503,'Hotel data is taking longer than expected. The calendar remains available; retry prices and events.') from None
    result['actions'] = {'editRates':is_hotel_admin(session) and 'hotel.finance.manage' in session.permissions,
                         'editProfile':is_hotel_admin(session) and 'hotel.properties.manage' in session.permissions}
    return result

@router.get('/day')
async def insights(date:date,session=Depends(require_hotel_business)):
    if 'hotel.reservations.read' not in session.permissions: raise HTTPException(403,'Booking access is required.')
    return await service.day_insights(session.tenant_db_name,date)

@router.get('/month-bookings')
async def month_bookings(start:date,response:Response,session=Depends(require_hotel_business)):
    if 'hotel.reservations.read' not in session.permissions: raise HTTPException(403,'Booking access is required.')
    response.headers['Cache-Control']='private, no-store'
    return await service.booking_month_snapshot(session.tenant_db_name,start,'hotel.finance.read' in session.permissions,'hotel.rooms.read' in session.permissions)

@router.get('/occupancy')
async def occupancy(start:date,session=Depends(require_hotel_business)):
    if not {'hotel.rooms.read','hotel.reservations.read'}.issubset(session.permissions): raise HTTPException(403,'Room and booking access are required.')
    try: return await service.occupancy_month(session.tenant_db_name,start)
    except PyMongoError: raise HTTPException(503,'Booking meter is temporarily unavailable. Retry without leaving the calendar.') from None

@router.get('/day/bookings')
async def day_bookings(date:date,kind:Literal['arrivals','departures','staying','created']='arrivals',offset:int=Query(0,ge=0),session=Depends(require_hotel_business)):
    if 'hotel.reservations.read' not in session.permissions: raise HTTPException(403,'Booking access is required.')
    return await service.day_bookings(session.tenant_db_name,date,kind,offset,'hotel.finance.read' in session.permissions)
@router.put('/rate')
async def rate(payload:RateWrite,session=Depends(require_hotel_business)):
    return await service.save_rate(session.tenant_db_name,payload,session.user_id)
@router.put('/note')
async def note(payload:NoteWrite,session=Depends(require_hotel_business)):
    return await service.save_note(session.tenant_db_name,payload,session.user_id)

class ResearchWrite(BaseModel):
    model_config=ConfigDict(extra='forbid')
    start:date
    connectionId:str=Field(min_length=1,max_length=48)
    model:str=Field(min_length=1,max_length=120)
    billingSource:Literal['provider']='provider'

@router.post('/research')
async def research(payload:ResearchWrite,key:str=Header(alias='Idempotency-Key'),session=Depends(require_hotel_business),svc=Depends(ai_service)):
    profile=await service.hotel_profile(session.tenant_db_name) or {}
    country=service.country_code(profile.get('country')); city=str(profile.get('city') or '').strip()
    if not country or not city: raise HTTPException(422,'Save the hotel city and country before finding nearby events.')
    body=JobCreate(purpose='hotel.events.research',capability='text',prompt=calendar_research.prompt_for(city[:120],country,payload.start),
                   connectionId=payload.connectionId,model=payload.model,billingSource='provider',maxCredits=0)
    return await run_in_threadpool(svc.create_job,body,key)

@router.get('/research/{key}')
def research_result(key:str,session=Depends(require_hotel_business),svc=Depends(ai_service)):
    return calendar_research.result(svc,key)
