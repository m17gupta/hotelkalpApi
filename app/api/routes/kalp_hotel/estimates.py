from app.api.routes.kalp_hotel.command_contract import HotelCommandRoute
from fastapi import APIRouter, Depends, Path, HTTPException
from app.core.security import get_current_session
from app.schemas.kalp_hotel.estimates import EstimateInput, EstimateSave, EstimateQuote, SavedEstimate
from app.services.kalp_hotel import estimates

router = APIRouter(route_class=HotelCommandRoute, prefix='/bookings/estimates', tags=['Hotel estimates v1'])


def authorize_adjustment(payload, session):
    if any(line.manual_adjustment or line.nightly_rate_override is not None for line in payload.lines) and 'hotel.finance.manage' not in (session.permissions or []):
        raise HTTPException(403, 'Finance management is required for a manual price adjustment.')


@router.post('/quote', response_model=EstimateQuote)
async def quote(payload: EstimateInput, session=Depends(get_current_session)):
    authorize_adjustment(payload, session)
    return await estimates.quote(session.tenant_db_name, payload)


@router.post('', status_code=201, response_model=SavedEstimate)
async def save(payload: EstimateSave, session=Depends(get_current_session)):
    authorize_adjustment(payload, session)
    return await estimates.save(session.tenant_db_name, payload, session.user_id)


@router.get('/{request_key}', response_model=SavedEstimate)
async def read(request_key: str = Path(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$'), session=Depends(get_current_session)):
    return await estimates.read(session.tenant_db_name, session.user_id, request_key)
