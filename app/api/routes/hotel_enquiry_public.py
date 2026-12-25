import html
import json
from pathlib import Path
from fastapi import APIRouter, Depends, Request, Response, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from app.db.session import get_db_session
from app.schemas.kalp_hotel.enquiries import EnquiryInput
from app.services.kalp_hotel import enquiries, enquiry_forms

router=APIRouter(prefix='/enquiry',tags=['Public Hotel enquiry'])

@router.get('/{slug}/{identity}',response_class=HTMLResponse)
async def page(slug:str,identity:str,db:Session=Depends(get_db_session)):
    async with enquiry_forms.public_context(db,slug,identity) as (name,tenant):
        config=await enquiry_forms.options(name,tenant.display_name)
    markup=(Path(__file__).parent/'hotel_enquiry.html').read_text(encoding='utf-8')
    markup=markup.replace('__HOTEL_NAME__',html.escape(config['name'])).replace('__CONFIG__',json.dumps(config,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026'))
    return HTMLResponse(markup,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer'})

@router.post('/{slug}/{identity}',status_code=201)
async def submit(slug:str,identity:str,payload:EnquiryInput,request:Request,response:Response,db:Session=Depends(get_db_session)):
    response.headers['Cache-Control']='no-store'
    async with enquiry_forms.public_context(db,slug,identity) as (name,tenant):
        await enquiry_forms.rate_limit(name,identity,request.client.host if request.client else 'unknown')
        if payload.website:return {'received':True}
        from datetime import datetime, UTC
        from zoneinfo import ZoneInfo
        from app.repositories.kalp_hotel.hotel_settings import get_first
        settings=await get_first(name)
        zone=ZoneInfo(settings.timezone or 'Asia/Kolkata') if settings else ZoneInfo('Asia/Kolkata')
        if payload.check_in < datetime.now(zone).date():raise HTTPException(422,'Choose today or a future arrival date.')
        saved=await enquiries.create(name,payload,actor='public:'+identity,public=True)
        return {'received':True,'reference':saved['bookingRef']}
