from datetime import date
from calendar import monthrange
from decimal import Decimal
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, status, Query
from app.core.hotel_admin import is_hotel_admin
from app.core.security import SessionContext, get_current_session
from app.schemas.kalp_hotel.pricing_rules import CreatePricingRuleRequest, UpdatePricingRuleRequest
from app.services.kalp_hotel import pricing_rules as service

router = APIRouter(prefix="/pricing-rules", tags=["kalp-hotel - Pricing Rules"])


@router.get('/calendar')
async def rate_calendar(room_type_id:str,start:date,months:Literal[6,12]=6,occupancy:int=1,session:SessionContext=Depends(get_current_session)):
    from app.repositories.kalp_hotel import room_types, pricing_rules
    from app.services.kalp_hotel.rate_calendar import calendar
    kind=await room_types.get_by_id(session.tenant_db_name,room_type_id)
    if not kind or kind.is_test:raise HTTPException(404,'Operational room type not found.')
    month_index=start.month-1+months;year=start.year+month_index//12;month=month_index%12+1
    end=date(year,month,min(start.day,monthrange(year,month)[1]))
    rules=[row.model_dump(by_alias=True) for row in await pricing_rules.list_all(session.tenant_db_name) if row.room_type_id==room_type_id and row.enabled and not row.is_test]
    return {'roomTypeId':room_type_id,'start':start.isoformat(),'endExclusive':end.isoformat(),'months':months,'occupancy':occupancy,'currency':kind.currency,
            'days':calendar(Decimal(str(kind.base_price)),start,end,occupancy,rules),
            'overlapPolicy':'Highest priority wins; narrower date range wins ties; stable rule ID resolves the final tie.'}


@router.get("")
async def list_all(session: SessionContext = Depends(get_current_session)):
    try:
        db_name = session.tenant_db_name
        return {"items": await service.list_all(db_name),"contractVersion":"hotel.pricing-rules.v2",
                "actions":{"manage":is_hotel_admin(session) and 'hotel.finance.manage' in session.permissions}}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create(
    payload: CreatePricingRuleRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        return await service.create(db_name, payload.model_dump(mode='json'))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("")
async def update(
    payload: UpdatePricingRuleRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        data = payload.model_dump(mode='json',exclude={"id"},exclude_unset=True)
        result = await service.update(db_name, payload.id, data)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pricing rule not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.delete("")
async def delete(
    id: str,
    expected_revision: int | None = Query(default=None,ge=0),
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        ok = await service.delete(db_name, id,expected_revision)
        if not ok:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pricing rule not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get("/{id}")
async def get_by_id(
    id: str,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        result = await service.get_by_id(db_name, id)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pricing rule not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("/{id}")
async def update_by_id(
    id: str,
    payload: UpdatePricingRuleRequest,
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        data = payload.model_dump(mode='json',exclude={"id"},exclude_unset=True)
        result = await service.update(db_name, id, data)
        if not result:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pricing rule not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.delete("/{id}")
async def delete_by_id(
    id: str,
    expected_revision: int | None = Query(default=None,ge=0),
    session: SessionContext = Depends(get_current_session),
):
    try:
        db_name = session.tenant_db_name
        ok = await service.delete(db_name, id,expected_revision)
        if not ok:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pricing rule not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

