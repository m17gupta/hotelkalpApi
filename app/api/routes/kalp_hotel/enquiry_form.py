from fastapi import APIRouter, Depends, HTTPException
from app.core.security import SessionContext, get_current_session
from app.services.kalp_hotel import enquiry_forms

router=APIRouter(prefix='/enquiry-form',tags=['Hotel enquiry form'])

@router.get('')
async def read(session:SessionContext=Depends(get_current_session)):
    return await enquiry_forms.read(session.tenant_db_name,session.tenant_slug)

@router.post('')
async def enable(session:SessionContext=Depends(get_current_session)):
    if not {'hotel.properties.manage','publishing.pages.manage'} <= set(session.permissions or []):
        raise HTTPException(403,'Hotel and website page management access is required to enable this form.')
    return await enquiry_forms.enable(session.tenant_db_name,session.tenant_slug,session.user_id)
