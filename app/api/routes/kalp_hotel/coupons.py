from app.api.routes.kalp_hotel.command_contract import HotelCommandRoute
from fastapi import APIRouter, Depends, Query
from app.core.security import get_current_session
from app.schemas.kalp_hotel.coupons import CouponPolicy, CouponUpdate, CouponResponse, CouponPage
from app.services.kalp_hotel import coupons

router = APIRouter(route_class=HotelCommandRoute, tags=['Hotel coupons v1'])


@router.get('/coupons', response_model=CouponPage)
async def catalog(offset: int = Query(default=0, ge=0, le=1000000), limit: int = Query(default=50, ge=1, le=100), session=Depends(get_current_session)):
    return await coupons.list_page(session.tenant_db_name, offset, limit)


@router.get('/bookings/coupons', response_model=CouponPage)
async def available(offset: int = Query(default=0, ge=0, le=1000000), limit: int = Query(default=50, ge=1, le=100), session=Depends(get_current_session)):
    return await coupons.list_page(session.tenant_db_name, offset, limit, available_only=True)


@router.post('/coupons', status_code=201, response_model=CouponResponse)
async def create(payload: CouponPolicy, session=Depends(get_current_session)):
    return await coupons.save(session.tenant_db_name, payload, session.user_id)


@router.put('/coupons', response_model=CouponResponse)
async def update(payload: CouponUpdate, session=Depends(get_current_session)):
    return await coupons.save(session.tenant_db_name, payload, session.user_id, payload.revision)
