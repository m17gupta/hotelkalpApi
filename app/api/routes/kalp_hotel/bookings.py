from fastapi import APIRouter, Depends, Header, HTTPException, status
from app.core.security import SessionContext, get_current_session
from app.schemas.kalp_hotel.bookings import CreateBookingRequest, UpdateBookingRequest, BaseQuoteRequest
from app.services.kalp_hotel import bookings as service
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

router = APIRouter(prefix="/bookings", tags=["kalp-hotel - Bookings"])

from app.schemas.kalp_hotel.booking_edit import BookingEdit
from app.services.kalp_hotel import booking_edit


def rate_edit_authority(payload, session):
    if (payload.nightly_rate_override is not None or payload.clear_rate_override) and 'hotel.finance.manage' not in (session.permissions or []):
        raise HTTPException(403, 'Finance management is required to override a booking room rate.')


@router.get('/{id}/edit-options')
async def edit_options(id: str, session: SessionContext = Depends(get_current_session)):
    return await booking_edit.options(session.tenant_db_name, id)


@router.post('/{id}/edit-preview')
async def preview_edit(id: str, payload: BookingEdit, session: SessionContext = Depends(get_current_session)):
    rate_edit_authority(payload, session)
    review, _ = await booking_edit.plan(session.tenant_db_name, id, payload)
    return review


@router.put('/{id}/edit')
async def save_edit(id: str, payload: BookingEdit, session: SessionContext = Depends(get_current_session)):
    rate_edit_authority(payload, session)
    return await booking_edit.save(session.tenant_db_name, id, payload, session.user_id)

class CancellationResolution(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    decision:Literal['approved','declined']
    reason:str=Field(min_length=3,max_length=500)
    expected_requested_at:str=Field(min_length=10,max_length=60)
    acknowledge_invoice_review:bool=False

@router.post('/{booking_id}/cancellation-resolution')
async def cancellation_resolution(booking_id:str,payload:CancellationResolution,session:SessionContext=Depends(get_current_session)):
    return await service.resolve_cancellation(session.tenant_db_name,booking_id,payload.model_dump(),session.user_id,session.permissions or [])


@router.get("/capabilities")
async def capabilities(session: SessionContext = Depends(get_current_session)):
    from app.services.kalp_hotel.hotel_settings import get_first
    settings = await get_first(session.tenant_db_name) or {}
    from app.schemas.kalp_hotel.visit_purpose import VISIT_PURPOSE_NAMES
    from app.core.hotel_booking_access import BOOKING_DATE_POLICY_VERSION, can_create_backdated_bookings
    return {"nightlyRateOverride": "hotel.finance.manage" in (session.permissions or []), "mealQuantities": True, "estimates": True, "coupons": True, "quoteContractVersion": "hotel.quote.v1", "baseQuotes": True, "timedReservations": True, "timezone": settings.get("timezone") or None,
            "bookingDatePolicyVersion": BOOKING_DATE_POLICY_VERSION, "backdatedBookings": can_create_backdated_bookings(session),
            "bookingRateOverridePolicyVersion": "hotel.booking-rate.v1", "bookingRateOverrides": can_create_backdated_bookings(session) and 'hotel.finance.manage' in (session.permissions or []),
            "visitPurposeContractVersion": "hotel.visit-purpose.v1", "visitPurposeOptions": [{"value": key, "label": label} for key, label in VISIT_PURPOSE_NAMES.items()]}


@router.post("/quote")
async def base_quote(payload: BaseQuoteRequest, session: SessionContext = Depends(get_current_session)):
    from app.services.kalp_hotel.base_quote import quote
    if (payload.manual_adjustment or payload.nightly_rate_override is not None) and "hotel.finance.manage" not in session.permissions: raise HTTPException(403, "Finance management is required for a manual price adjustment.")
    from app.services.kalp_hotel.room_type_options import require_type
    await require_type(session.tenant_db_name, payload.room_type_id)
    return await quote(session.tenant_db_name, payload.model_dump())


@router.get("")
async def list_all(session: SessionContext = Depends(get_current_session)):
    try:
        db_name = session.tenant_db_name
        return {"items": await service.list_all(db_name)}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Hotel reservation operation failed.")


@router.post("", status_code=status.HTTP_201_CREATED)
async def create(
    payload: CreateBookingRequest,
    session: SessionContext = Depends(get_current_session),
    request_key: str | None = Header(default=None, alias='Idempotency-Key', max_length=100),
):
    try:
        db_name = session.tenant_db_name
        if (payload.apply_base_quote and payload.manual_adjustment or payload.nightly_rate_override is not None) and "hotel.finance.manage" not in session.permissions: raise HTTPException(403, "Finance management is required for a manual price adjustment.")
        return await service.create(db_name, payload.model_dump(), request_key=request_key, actor_id=session.user_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Hotel reservation operation failed.")


@router.put("")
async def update(
    payload: UpdateBookingRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        if (payload.apply_base_quote and payload.manual_adjustment or payload.nightly_rate_override is not None) and "hotel.finance.manage" not in session.permissions: raise HTTPException(403, "Finance management is required for a manual price adjustment.")
        data = {k: v for k, v in payload.model_dump(exclude={"id"}, exclude_unset=True).items() if v is not None}
        if 'visit_purpose' in payload.model_fields_set: data['visit_purpose'] = payload.visit_purpose
        result = await service.update(db_name, payload.id, data)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Hotel reservation operation failed.")


@router.delete("")
async def delete(
    id: str,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        ok = await service.delete(db_name, id)
        if not ok:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Hotel reservation operation failed.")


@router.get("/my-bookings")
async def list_my_bookings(session: SessionContext = Depends(get_current_session)):
    try:
        db_name = session.tenant_db_name
        return {"items": await service.list_by_customer(db_name, session.user_id)}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Hotel reservation operation failed.")


@router.get("/{id}")
async def get_by_id(
    id: str,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        result = await service.get_by_id(db_name, id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Hotel reservation operation failed.")


@router.put("/{id}")
async def update_by_id(
    id: str,
    payload: UpdateBookingRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        if (payload.apply_base_quote and payload.manual_adjustment or payload.nightly_rate_override is not None) and "hotel.finance.manage" not in session.permissions: raise HTTPException(403, "Finance management is required for a manual price adjustment.")
        data = {k: v for k, v in payload.model_dump(exclude={"id"}).items() if v is not None}
        if 'visit_purpose' in payload.model_fields_set: data['visit_purpose'] = payload.visit_purpose
        result = await service.update(db_name, id, data)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Hotel reservation operation failed.")


@router.delete("/{id}")
async def delete_by_id(
    id: str,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        ok = await service.delete(db_name, id)
        if not ok:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Hotel reservation operation failed.")

