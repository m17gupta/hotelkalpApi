from fastapi import APIRouter,Depends,Response
from app.core.security import get_current_session
from app.services.kalp_hotel import finance_ledger as service

router=APIRouter(prefix='/finance-ledger',tags=['Hotel invoice settlement'])
from app.schemas.finance_ledger import Entry

@router.get('/{invoice_id}')
async def read(invoice_id:str,response:Response,session=Depends(get_current_session)):
    response.headers['Cache-Control']='private, no-store'
    return await service.read(session.tenant_db_name,invoice_id)

@router.post('/{invoice_id}')
async def record(invoice_id:str,payload:Entry,response:Response,session=Depends(get_current_session)):
    response.headers['Cache-Control']='private, no-store'
    return await service.record(session.tenant_db_name,invoice_id,payload.model_dump(),session.user_id)
