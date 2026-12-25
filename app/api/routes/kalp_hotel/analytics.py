from fastapi import APIRouter, Depends, HTTPException, Response
from app.core.hotel_access import require_hotel_business
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database
from app.services.kalp_hotel import analytics as service
from app.api.routes.kalp_hotel.bootstrap import bootstrap

router=APIRouter(prefix='/workspace',tags=['Hotel analytics'])

def database(session): return get_hotel_database(get_settings(),database_name=session.tenant_db_name)
def require(session, permission):
    if permission not in (session.permissions or []): raise HTTPException(403,'This Hotel action is not permitted.')

@router.get('/analytics-data')
async def analytics(response:Response,session=Depends(require_hotel_business)):
    require(session,'hotel.reservations.read')
    data=await bootstrap('bookings',response,offset=0,limit=200,include_test=True,session=session)
    # Do not claim a complete analytic projection when the bounded page is partial.
    if data['nextOffset'] is not None:raise HTTPException(409,'Analytics supports up to 200 bookings in this view. Use the scoped booking report for larger datasets.')
    data['finance']=await service.finance_projection(database(session)) if 'hotel.finance.read' in (session.permissions or []) else None
    return data
