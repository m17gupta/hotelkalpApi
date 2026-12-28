from fastapi import APIRouter, Depends, HTTPException, Response

from app.core.authz import require_permission
from app.db.session import get_db_session
from app.services import business_allocations as allocations
from app.services.kalp_hotel import business_features
from app.core.config import get_settings
from app.core.security import SessionContext
from app.db.mongo import get_runtime_motor_database
from app.schemas.finance_register import ConnectionUpdate, ManualExpense
from app.services import finance_register

def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/finance", tags=["Finance Register"], dependencies=[Depends(private_response)])


def database_for(session: SessionContext):
    if not session.tenant_db_name:
        raise HTTPException(422, "Select a business first")
    return get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)


async def capabilities(session, db):
    if not session.tenant_id or not session.tenant_db_name or not session.user_id:
        raise HTTPException(403, "Business scope required")
    from app.db.models import TenantModel
    tenant = db.get(TenantModel, session.tenant_id)
    if not tenant or tenant.mongo_db_name != session.tenant_db_name or tenant.slug != session.tenant_slug:
        raise HTTPException(403, "Business database scope changed")
    allocation = allocations.read(db, session.tenant_id)
    flags = (await business_features.snapshot(session.tenant_db_name))['flags']
    enabled = set()
    for name, keys in allocations.FINANCE_APPS.items():
        module = name + '.workspace'
        if not flags.get(name) or not allocation['modules'].get(module):
            continue
        try:
            allocations.require_module(db, session.tenant_id, module)
        except PermissionError:
            continue
        for key in keys:
            if allocation['features'].get(key):
                try:
                    allocations.require_feature(db, session.tenant_id, key)
                    enabled.add(key)
                except PermissionError:
                    continue
    return enabled


def check(enabled, key):
    if key not in enabled:
        raise HTTPException(403, "This feature is inactive for the selected business.")


async def register_data(session, db, *, include_expenses=True, insights=False):
    enabled = await capabilities(session, db)
    check(enabled, "finance.register")
    if insights:
        check(enabled, "finance.insights")
    hotel = "finance.hotel_projection" in enabled and {"hotel.finance.read", "hotel.reservations.read"} <= set(session.permissions)
    if hotel:
        try:
            allocations.require_module(db, session.tenant_id, "hotel.finance")
            allocations.require_feature(db, session.tenant_id, "hotel.finance.stay_invoices")
        except PermissionError:
            hotel = False
    result = await finance_register.list_register(database_for(session), hotel=hotel, expenses=include_expenses and "expenses.history" in enabled)
    result["features"] = sorted(enabled)
    result["canConnect"] = bool(hotel and {"hotel.finance.manage", "finance.register.manage"} <= set(session.permissions))
    return result


@router.get("/review")
async def review(session=Depends(require_permission("finance.register.read")), db=Depends(get_db_session)):
    result = await register_data(session, db, include_expenses=False, insights=True)
    checks = [label for label in ("Outstanding", "Refund due")
              if any(bar["values"].get(label, 0) > 0 for bar in result["bars"])]
    return {"bars": result["bars"], "checks": checks,
            "hotelConnected": bool((result["connection"] or {}).get("enabled"))}


@router.get("/expenses")
async def expenses(session=Depends(require_permission("finance.register.read")), db=Depends(get_db_session)):
    enabled = await capabilities(session, db)
    check(enabled, "expenses.history")
    rows = await finance_register.expense_history(database_for(session))
    return {"features": sorted(enabled), "records": rows, "bars": finance_register.breakdown(rows)}


@router.get("/register")
async def register(db=Depends(get_db_session), session: SessionContext = Depends(require_permission("finance.register.read"))):
    return await register_data(session, db)


@router.get("/connections/hotel")
async def hotel_connection(db=Depends(get_db_session), session: SessionContext = Depends(require_permission("finance.register.read"))):
    enabled = await capabilities(session, db)
    check(enabled, "finance.register")
    check(enabled, "finance.hotel_projection")
    if "hotel.finance.read" not in session.permissions:
        raise HTTPException(403, "Hotel finance access required")
    return await finance_register.connection_state(database_for(session))


@router.put("/connections/hotel")
async def update_hotel_connection(payload: ConnectionUpdate, db=Depends(get_db_session),
                                  session: SessionContext = Depends(require_permission("finance.register.manage"))):
    enabled = await capabilities(session, db)
    check(enabled, "finance.hotel_projection")
    check(enabled, "finance.register")
    if not {"hotel.finance.manage", "hotel.finance.read", "hotel.reservations.read"} <= set(session.permissions):
        raise HTTPException(403, "Hotel finance and reservation access required")
    try:
        allocations.require_module(db, session.tenant_id, "hotel.finance")
        allocations.require_feature(db, session.tenant_id, "hotel.finance.stay_invoices")
    except PermissionError:
        raise HTTPException(403, "Hotel source unavailable") from None
    return await finance_register.configure_hotel(database_for(session), enabled=payload.enabled,
                                                   expected_revision=payload.expected_revision, actor=session.user_id)


@router.post("/expenses", status_code=201)
async def record_expense(payload: ManualExpense, db=Depends(get_db_session),
                         session: SessionContext = Depends(require_permission("finance.register.manage"))):
    check(await capabilities(session, db), "expenses.capture")
    return await finance_register.create_expense(database_for(session), payload.model_dump(), session.user_id)
