import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response

from app.api.routes.kalp_hotel import bookings, reservation_groups
from app.core.hotel_access import require_hotel_business
from app.core.hotel_booking_access import can_create_backdated_bookings
from app.core.security import SessionContext, get_current_session
from app.db.session import get_db_session


def session(role='tenant_staff', permissions=None, **changes):
    values = dict(user_id='operator-fixture', email='operator@example.invalid',
                  tenant_id='hotel-fixture', tenant_slug='fixture-hotel', agency_id=None,
                  tenant_db_name='fixture_hotel', role=role,
                  permissions=permissions if permissions is not None else
                  ['hotel.reservations.read', 'hotel.reservations.manage'])
    return SessionContext(**(values | changes))


@pytest.mark.parametrize('role,allowed', [
    ('super_admin', True), ('platform_admin', True), ('tenant_admin', True),
    ('tenant_staff', True), ('custom_reception', True), ('customer', False),
    ('user', False), ('guest', False), ('platform_staff', False),
    ('hotel_housekeeping', False),
])
def test_backdate_projection_uses_operational_grant_and_principal_kind(role, allowed):
    assert can_create_backdated_bookings(session(role)) is allowed
    assert not can_create_backdated_bookings(session(role, permissions=['hotel.reservations.read']))


@pytest.mark.parametrize('changes', [
    {'user_id': None}, {'tenant_id': None}, {'tenant_db_name': None},
    {'tenant_id': 'platform_control'}, {'role_context_role': 'customer'},
    {'role_context_role': 'hotel_housekeeping'},
])
def test_missing_scope_and_assumed_customer_context_cannot_backdate(changes):
    assert not can_create_backdated_bookings(session('super_admin', **changes))


@pytest.fixture
def api(monkeypatch):
    saved = []
    tenant = SimpleNamespace(id='hotel-fixture', slug='fixture-hotel',
                             mongo_db_name='fixture_hotel', vertical_packs='hotel')
    db = SimpleNamespace(get=lambda model, identity: tenant if identity == tenant.id else None)
    monkeypatch.setattr('app.services.business_allocations.require_module', lambda *args: None)
    monkeypatch.setattr('app.services.business_allocations.require_feature', lambda *args: None)

    async def create(name, data, **kwargs):
        saved.append((name, data, kwargs))
        return {'id': 'fixture-booking', 'checkIn': data['check_in']}

    async def settings(name):
        return {'timezone': 'Asia/Kolkata'}

    monkeypatch.setattr(bookings.service, 'create', create)
    monkeypatch.setattr('app.services.kalp_hotel.hotel_settings.get_first', settings)
    app = FastAPI()
    router = APIRouter(dependencies=[Depends(require_hotel_business)])
    router.include_router(bookings.router)
    router.include_router(reservation_groups.router)
    app.include_router(router, prefix='/hotel')
    app.dependency_overrides[get_db_session] = lambda: db
    return app, saved


PAYLOAD = dict(guest_name='Fixture Guest', guest_email='guest@example.invalid', guest_phone='',
               room_type_id='room-type', room_type_name='Fixture room', room_number='101',
               check_in='2020-02-01', check_out='2020-02-03', nights=2, adults=1)


@pytest.mark.parametrize('prefix', ['/hotel'])
@pytest.mark.parametrize('role,expected', [('super_admin', 201), ('tenant_admin', 201),
                                         ('tenant_staff', 201), ('customer', 403), ('user', 403)])
def test_historical_create_and_capability_match_for_both_aliases(api, prefix, role, expected):
    app, saved = api
    app.dependency_overrides[get_current_session] = lambda: session(role)
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
            capability = await client.get(prefix+'/bookings/capabilities')
            assert capability.status_code == 200, capability.text
            assert capability.json()['bookingDatePolicyVersion'] == 'hotel.booking-dates.v1'
            assert capability.json()['backdatedBookings'] is (expected == 201)
            return await client.post(prefix+'/bookings', json=PAYLOAD)
    result = asyncio.run(scenario())
    assert result.status_code == expected
    assert bool(saved) is (expected == 201)
    if saved:
        assert saved[0][0] == 'fixture_hotel'
        assert saved[0][1]['check_in'] == '2020-02-01'
        assert saved[0][2]['actor_id'] == 'operator-fixture'


def test_foreign_scope_and_read_only_operator_rejected_before_write(api):
    app, saved = api
    app.dependency_overrides[get_current_session] = lambda: session()
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
            result = await client.post('/hotel/bookings', json=PAYLOAD, headers={'x-tenant-db': 'other_hotel'})
            assert result.status_code == 403
            app.dependency_overrides[get_current_session] = lambda: session(permissions=['hotel.reservations.read'])
            result = await client.post('/hotel/bookings', json=PAYLOAD)
            assert result.status_code == 403
    asyncio.run(scenario())
    assert not saved


@pytest.mark.parametrize('prefix', ['/hotel'])
def test_customer_cannot_bypass_guard_using_group_endpoint(api, prefix):
    app, saved = api
    async def actor():
        return session('customer')
    app.dependency_overrides[get_current_session] = actor
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
            result = await client.post(prefix+'/reservation-groups', json={})
            assert result.status_code == 403
    asyncio.run(scenario())
    assert not saved


def test_public_customer_date_guard_remains_active(monkeypatch):
    from app.api.routes import hotel_enquiry_public
    from app.schemas.kalp_hotel.enquiries import EnquiryInput

    @asynccontextmanager
    async def context(*args):
        yield 'fixture_hotel', SimpleNamespace()

    save = AsyncMock(return_value={'bookingRef': 'fixture-reference'})
    monkeypatch.setattr(hotel_enquiry_public.enquiry_forms, 'public_context', context)
    monkeypatch.setattr(hotel_enquiry_public.enquiry_forms, 'rate_limit', AsyncMock())
    monkeypatch.setattr('app.repositories.kalp_hotel.hotel_settings.get_first', AsyncMock(return_value=SimpleNamespace(timezone='Asia/Kolkata')))
    monkeypatch.setattr(hotel_enquiry_public.enquiries, 'create', save)
    request = Request({'type': 'http', 'method': 'POST', 'path': '/', 'headers': [], 'client': ('127.0.0.1', 1)})
    async def scenario():
        historic = EnquiryInput(guest_name='Fixture Guest', guest_phone='0000000000', check_in='2020-02-01', check_out='2020-02-03', request_key='backdate-public-fixture')
        with pytest.raises(HTTPException) as blocked:
            await hotel_enquiry_public.submit('fixture', 'business', historic, request, Response(), None)
        assert blocked.value.status_code == 422
        save.assert_not_awaited()
        future = date.today() + timedelta(days=10)
        payload = historic.model_copy(update={'check_in': future, 'check_out': future+timedelta(days=2)})
        result = await hotel_enquiry_public.submit('fixture', 'business', payload, request, Response(), None)
        assert result['received'] is True
        assert save.await_args.kwargs['public'] is True
    asyncio.run(scenario())
