from fastapi import APIRouter, Depends, HTTPException, Query
from app.core.security import SessionContext, get_current_session
from app.schemas.kalp_hotel.enquiries import StaffEnquiryInput, EnquiryConversion, BulkEnquiryConversion
from app.services.kalp_hotel import enquiries
from app.services.kalp_hotel import enquiry_proposals
from app.schemas.kalp_hotel.enquiry_proposals import ProposalInput, ProposalSave
from app.db.session import get_db_session
from app.db.models import TenantModel
from sqlalchemy.orm import Session

router=APIRouter(prefix='/bookings/enquiries',tags=['Hotel enquiries'])

@router.get('/options')
async def options(session:SessionContext=Depends(get_current_session)):
    return await enquiries.options(session.tenant_db_name)

@router.post('',status_code=201)
async def create(payload:StaffEnquiryInput,session:SessionContext=Depends(get_current_session)):
    return await enquiries.create(session.tenant_db_name,payload,actor=session.user_id)

@router.get('/{identity}/quote')
async def quote(identity:str,room_type_id:str,booking_source_id:str,room_number:str='',status:str='pending',session:SessionContext=Depends(get_current_session)):
    if status not in {'pending','confirmed'}:raise HTTPException(422,'Choose Pending or Confirmed.')
    result,_=await enquiries.conversion_quote(session.tenant_db_name,identity,room_type_id,room_number,booking_source_id,status)
    return result

@router.post('/{identity}/convert')
async def convert(identity:str,payload:EnquiryConversion,session:SessionContext=Depends(get_current_session)):
    return await enquiries.convert(session.tenant_db_name,identity,payload)


@router.post('/{identity}/bulk-quote')
async def bulk_quote(identity:str,payload:BulkEnquiryConversion,session:SessionContext=Depends(get_current_session)):
    result, _, _ = await enquiries.bulk_quote(session.tenant_db_name, identity, payload)
    return result


@router.post('/{identity}/bulk-convert')
async def bulk_convert(identity:str,payload:BulkEnquiryConversion,session:SessionContext=Depends(get_current_session)):
    return await enquiries.bulk_convert(session.tenant_db_name, identity, payload, session.user_id)


def proposal_business(session, db, payload):
    if payload.discount and 'hotel.finance.manage' not in (session.permissions or []):
        raise HTTPException(403, 'Finance permission is required to discount a proposal.')
    tenant = db.get(TenantModel, session.tenant_id)
    if not tenant:
        raise HTTPException(403, 'Select a registered hotel business.')
    return tenant.display_name


@router.get('/{identity}/proposals')
async def proposals(identity:str,session:SessionContext=Depends(get_current_session)):
    return await enquiry_proposals.list_saved(session.tenant_db_name, identity)


@router.post('/{identity}/proposals/preview')
async def proposal_preview(identity:str,payload:ProposalInput,session:SessionContext=Depends(get_current_session),db:Session=Depends(get_db_session)):
    return await enquiry_proposals.preview(session.tenant_db_name, identity, payload, proposal_business(session,db,payload))


@router.post('/{identity}/proposals',status_code=201)
async def proposal_save(identity:str,payload:ProposalSave,session:SessionContext=Depends(get_current_session),db:Session=Depends(get_db_session)):
    return await enquiry_proposals.save(session.tenant_db_name, identity, payload, session.user_id, proposal_business(session,db,payload))
