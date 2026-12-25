from datetime import date, datetime
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from app.core.hotel_access import require_hotel_business
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database
from app.services.kalp_hotel import review_batch as service
from app.api.routes.kalp_hotel.bootstrap import bootstrap

router=APIRouter(prefix='/workspace',tags=['Hotel review data'])
def database(session):return get_hotel_database(get_settings(),database_name=session.tenant_db_name)
def require(session, permission):
    if permission not in (session.permissions or []):raise HTTPException(403,'This Hotel action is not permitted.')
class BatchRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expectedTenantId:str
    expectedPropertyId:str|None=None  # Deprecated compatibility field; never a selector.
    anchor:date
    confirmTestOnly:bool

@router.post('/test-batches/{batch}')
async def create(batch:str,payload:BatchRequest,session=Depends(require_hotel_business)):
    if session.role not in {'super_admin','platform_owner','platform_admin'}:raise HTTPException(403,'Only platform administrators may create an explicitly authorized review batch.')
    for permission in ('hotel.properties.manage','hotel.rooms.manage','hotel.reservations.manage','hotel.finance.manage'):require(session,permission)
    scope=None
    if payload.expectedTenantId!=session.tenant_id:raise HTTPException(403,'The confirmed business does not match this session.')
    if not payload.confirmTestOnly or payload.anchor>datetime.now(ZoneInfo('Asia/Kolkata')).date():raise HTTPException(422,'Confirm test-only data with a current or historical anchor.')
    import re
    if not re.fullmatch(r'hotel-review-[a-zA-Z0-9-]{8,60}',batch):raise HTTPException(422,'Use a stable Hotel review batch key.')
    return await service.create_batch(database(session),session,scope,payload.anchor,batch)

@router.get('/test-batches/{batch}')
async def manifest(batch:str,response:Response,session=Depends(require_hotel_business)):
    if session.role not in {'super_admin','platform_owner','platform_admin'}:raise HTTPException(403,'Review manifests are restricted to platform administrators.')
    require(session,'hotel.reservations.read');response.headers['Cache-Control']='private, no-store'
    rows=await database(session)['hotel_review_batches'].find({'batchId':batch}).limit(2).to_list(length=2)
    if len(rows)>1:raise HTTPException(409,'Multiple historical review batches share this key. Reconcile their manifests.')
    row=rows[0] if rows else None
    if not row:raise HTTPException(404,'No review batch exists in this business.')
    return {k:v for k,v in row.items() if k not in {'_id','_property_id'}}

@router.get('/analytics-data')
async def analytics(response:Response,session=Depends(require_hotel_business)):
    require(session,'hotel.reservations.read')
    data=await bootstrap('bookings',response,offset=0,limit=200,include_test=True,session=session)
    # Do not claim a complete analytic projection when the bounded page is partial.
    if data['nextOffset'] is not None:raise HTTPException(409,'Analytics supports up to 200 bookings in this view. Use the scoped booking report for larger datasets.')
    data['finance']=await service.finance_projection(database(session)) if 'hotel.finance.read' in (session.permissions or []) else None
    return data
