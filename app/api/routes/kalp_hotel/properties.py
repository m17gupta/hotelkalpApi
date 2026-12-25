"""Retired Hotel property selector. Business/tenant is the only operational scope."""
from fastapi import APIRouter, Depends, HTTPException, Response
from app.core.hotel_access import require_hotel_business
from app.core.security import SessionContext
from app.db.mongo import get_runtime_motor_database  # Legacy test/import compatibility; no scope resolution.

router=APIRouter(prefix='/property-listings',dependencies=[Depends(require_hotel_business)])

@router.get('',deprecated=True)
async def list_properties(response:Response,session:SessionContext=Depends(require_hotel_business)):
    response.headers['Cache-Control']='private, no-store'
    return {'items':[], 'mode':'business', 'canManage':False, 'businessId':session.tenant_id,
            'scopeModel':'hotel.business.v1', 'propertySelectionRequired':False}


async def hotel_property_context(*args,**kwargs):
    # Import compatibility only; not a route dependency or an access decision.
    yield None
