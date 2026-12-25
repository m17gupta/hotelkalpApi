from datetime import date
from fastapi import APIRouter, Depends, Response, HTTPException
from pymongo.errors import PyMongoError
from app.core.hotel_access import require_hotel_business
from app.services.kalp_hotel.booking_report import read_report
from app.services.kalp_hotel.booking_monthly_report import read_monthly_report
from app.schemas.kalp_hotel.booking_report import BookingReportResponse, BookingMonthlyReport
from app.schemas.kalp_hotel.hotel_settings import HotelConfigurationError

router=APIRouter(prefix='/reports',tags=['Hotel operational reports'])


@router.get('/bookings', responses={200: {'model': BookingReportResponse}})
async def booking_report(response:Response,start:date,end:date,session=Depends(require_hotel_business)):
    response.headers['Cache-Control']='private, no-store'
    try: return await read_report(session.tenant_db_name,start,end)
    except PyMongoError: raise HTTPException(503,'Hotel report data is temporarily unavailable.') from None


@router.get('/bookings/monthly', response_model=BookingMonthlyReport,
            responses={409: {'model': HotelConfigurationError}, 503: {'model': HotelConfigurationError}})
async def monthly_booking_report(response:Response,start:date,end:date,session=Depends(require_hotel_business)):
    response.headers['Cache-Control']='private, no-store'
    try: return await read_monthly_report(session.tenant_db_name,start,end)
    except PyMongoError: raise HTTPException(503,'Hotel report data is temporarily unavailable.') from None
