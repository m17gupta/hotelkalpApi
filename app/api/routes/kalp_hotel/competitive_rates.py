from datetime import date
from fastapi import APIRouter, Depends, Response
from app.core.security import SessionContext, get_current_session
from app.services.kalp_hotel import competitive_rates as service

router=APIRouter(prefix='/competitive-rates',tags=['kalp-hotel - Competitive rates'])

@router.get('')
async def read(response:Response,session:SessionContext=Depends(get_current_session)):
 response.headers['Cache-Control']='private, no-store'
 return await service.read(session.tenant_db_name)

@router.get('/compare')
async def compare(week_start:date,selected_date:date,room_type_id:str,occupancy:int,currency:str,response:Response,session:SessionContext=Depends(get_current_session)):
 data=await service.read(session.tenant_db_name)
 response.headers['Cache-Control']='private, no-store'
 return {**data,'weekStart':week_start.isoformat(),'roomTypeId':room_type_id,'occupancy':occupancy,'currency':currency,
         'selectedDate':selected_date.isoformat(),'summaries':service.weekly_summary(data['observations'],week_start,room_type_id,occupancy,currency,selected_date)}

@router.post('/competitors',status_code=201)
async def add_competitor(payload:service.Competitor,session:SessionContext=Depends(get_current_session)):
 return await service.save_competitor(session.tenant_db_name,payload,str(session.user_id))

@router.put('/competitors/{identity}')
async def edit_competitor(identity:str,payload:service.Competitor,session:SessionContext=Depends(get_current_session)):
 return await service.save_competitor(session.tenant_db_name,payload,str(session.user_id),identity)

@router.post('/observations',status_code=201)
async def add_observation(payload:service.Observation,session:SessionContext=Depends(get_current_session)):
 return await service.record(session.tenant_db_name,payload,str(session.user_id))
