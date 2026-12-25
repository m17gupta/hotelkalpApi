"""Monthly check-in counts and their day drill-down share filters and scope."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.kalp_hotel.mobile_operations import router
from app.core.security import get_current_session
from app.db.hotel_scope import PropertyDatabase
from app.services.kalp_hotel import mobile_operations, reservation_status


@pytest.fixture
def calendar_client():
    mongo = pytest.importorskip('mongomock_motor').AsyncMongoMockClient()
    raw = mongo['calendar_fixture']
    scoped = PropertyDatabase(raw, {'id': 'hotel-a', 'database': raw.name})
    base = {'_property_id': 'hotel-a', 'guestName': 'Calendar Guest', 'checkIn': '2028-02-10',
            'checkOut': '2028-02-12', 'status': 'confirmed', 'roomNumber': '101', 'bookingSourceId': 'direct', 'groupId': 'group-a'}
    rows = [{**base, '_id': f'arrival-{n:02d}'} for n in range(25)]
    rows += [
        {**base, '_id': 'leap', 'checkIn': '2028-02-29', 'checkOut': '2028-03-01'},
        {**base, '_id': 'timestamp', 'checkIn': '2028-02-10T11:00:00+05:30'},
        {**base, '_id': 'unassigned', 'roomNumber': None},
        {**base, '_id': 'cancelled', 'status': 'cancelled'},
        {**base, '_id': 'other-source', 'bookingSourceId': 'ota'},
        {**base, '_id': 'next-month', 'checkIn': '2028-03-01'},
        {**base, '_id': 'ongoing-stay', 'checkIn': '2028-01-31'},
        {**base, '_id': 'enquiry', 'isEnquiry': True},
        {**base, '_id': 'legacy-enquiry', 'is_enquiry': True},
        *[{**base, '_id': flag, flag: True} for flag in ('isTest', 'is_test', 'sampleData', 'sample_data')],
        {**base, '_id': 'another-hotel', '_property_id': 'hotel-b'},
        {**base, '_id': 'alias-conflict', 'checkIn': '2028-03-01', 'check_in': '2028-02-10'},
        {**{k: v for k, v in base.items() if k != 'checkIn'}, '_id': 'legacy-date', 'check_in': '2028-02-10'},
    ]
    asyncio.run(raw['bookings'].insert_many(rows))
    asyncio.run(raw['hotel_invoices'].insert_many([
        {'_id':'owned-invoice','_property_id':'hotel-a','status':'issued','sourceType':'manual'},
        {'_id':'other-invoice','_property_id':'hotel-b','status':'issued','sourceType':'manual'},
    ]))
    app = FastAPI(); app.include_router(router)
    session = SimpleNamespace(tenant_db_name=raw.name, permissions=['hotel.reservations.read'])
    app.dependency_overrides[get_current_session] = lambda: session
    with patch.object(mobile_operations, 'database', return_value=scoped), \
            patch.object(reservation_status, 'database', return_value=scoped), TestClient(app) as client:
        yield client, session


def test_calendar_counts_all_pages_and_matches_day_and_month_lists(calendar_client):
    client, _ = calendar_client
    response = client.get('/workspace/mobile/booking-calendar', params={'month': '2028-02'})
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'private, no-store'
    result = response.json()
    assert result['basis'] == 'check-in' and result['total'] == 31
    days = {row['date']: row['count'] for row in result['days']}
    assert len(days) == 29 and days['2028-02-29'] == 1
    assert days['2028-02-10'] == 30 and days['2028-02-11'] == 0
    first = client.get('/workspace/mobile/bookings', params={'checkInDay': '2028-02-10'}).json()
    second = client.get('/workspace/mobile/bookings', params={'checkInDay': '2028-02-10', 'offset': 20}).json()
    assert first['total'] == second['total'] == days['2028-02-10']
    assert len(first['items']) == 20 and len(second['items']) == 10
    ids = [row['id'] for row in first['items'] + second['items']]
    assert len(set(ids)) == 30 and 'legacy-date' in ids and 'timestamp' in ids
    assert 'ongoing-stay' not in ids and 'another-hotel' not in ids and 'alias-conflict' not in ids
    monthly = client.get('/workspace/mobile/bookings', params={'checkInMonth': '2028-02'}).json()
    assert monthly['total'] == result['total']
    empty = client.get('/workspace/mobile/bookings', params={'checkInDay': '2028-02-11'}).json()
    assert empty['total'] == 0 and empty['items'] == []
    # All-dates remains unchanged and includes enquiries.
    all_rows = client.get('/workspace/mobile/bookings', params={'limit': 100}).json()['items']
    assert {'enquiry', 'legacy-enquiry'}.issubset({row['id'] for row in all_rows})


@pytest.mark.parametrize('filters,expected', [
    ({'status': 'confirmed'}, 29), ({'status': 'pending'}, 1),
    ({'status': 'cancelled'}, 1), ({'sourceId': 'ota'}, 1),
    ({'status': 'pending', 'sourceId': 'ota'}, 0),
    ({'search': 'Calendar'}, 31),
])
def test_calendar_and_list_apply_identical_filters(calendar_client, filters, expected):
    client, _ = calendar_client
    result = client.get('/workspace/mobile/booking-calendar', params={'month': '2028-02', **filters})
    assert result.status_code == 200
    assert result.json()['total'] == expected
    listing = client.get('/workspace/mobile/bookings', params={'checkInMonth': '2028-02', **filters})
    assert listing.status_code == 200 and listing.json()['total'] == expected


def test_calendar_validates_dates_and_respects_reservations_permission(calendar_client):
    client, session = calendar_client
    for month in ('2028-13', '2028-2', '0000-01', '9999-12'):
        assert client.get('/workspace/mobile/booking-calendar', params={'month': month}).status_code == 422
    assert client.get('/workspace/mobile/bookings', params={'checkInDay': '9999-12-31'}).status_code == 422
    assert client.get('/workspace/mobile/booking-calendar', params={'month': '2028-02', 'status': 'bad'}).status_code == 422
    january = client.get('/workspace/mobile/booking-calendar', params={'month': '2029-01'}).json()
    assert len(january['days']) == 31 and january['total'] == 0
    session.permissions = ['hotel.rooms.read']
    assert client.get('/workspace/mobile/booking-calendar', params={'month': '2028-02'}).status_code == 403
    assert client.get('/workspace/mobile/bookings', params={'checkInDay': '2028-02-10'}).status_code == 403


def test_departure_calendar_and_paginated_list_share_scope_and_filters(calendar_client):
    client, _ = calendar_client
    calendar = client.get('/workspace/mobile/booking-calendar', params={'month':'2028-02','dateBasis':'check-out'}).json()
    assert calendar['basis'] == 'check-out'
    day = next(row for row in calendar['days'] if row['date'] == '2028-02-12')
    first = client.get('/workspace/mobile/bookings', params={'dateDay':'2028-02-12','dateBasis':'check-out'}).json()
    second = client.get('/workspace/mobile/bookings', params={'dateDay':'2028-02-12','dateBasis':'check-out','offset':20}).json()
    assert day['count'] == first['total'] == second['total'] == 33
    assert len(first['items']) == 20 and len(second['items']) == 13
    ids = {row['id'] for row in first['items'] + second['items']}
    assert 'ongoing-stay' in ids and 'another-hotel' not in ids and 'enquiry' not in ids
    scoped = client.get('/workspace/mobile/bookings', params={'dateMonth':'2028-02','dateBasis':'check-out','sourceId':'ota','status':'confirmed'}).json()
    assert scoped['total'] == 1 and scoped['items'][0]['id'] == 'other-source'


def test_dashboard_movement_and_group_filters_do_not_fall_back_to_all_bookings(calendar_client):
    client, _ = calendar_client
    params = {'dateDay':'2028-02-10','movement':'arrivals','groupId':'group-a'}
    result = client.get('/workspace/mobile/bookings',params={**params,'limit':100}).json()
    assert result['total'] == 29
    assert 'cancelled' not in {row['id'] for row in result['items']}
    assert client.get('/workspace/mobile/bookings',params={**params,'groupId':'foreign-group'}).json()['total'] == 0
    counts = client.get('/workspace/mobile/booking-calendar',params={'month':'2028-02','movement':'arrivals','groupId':'group-a'}).json()
    assert next(row['count'] for row in counts['days'] if row['date']=='2028-02-10') == result['total']


def test_upcoming_is_supported_on_both_calendar_and_listing(calendar_client):
    from zoneinfo import ZoneInfo
    from app.services.kalp_hotel import mobile_metrics
    async def timezone(_): return 'UTC', ZoneInfo('UTC')
    client, _ = calendar_client
    with patch.object(mobile_metrics,'timezone',timezone):
        listing = client.get('/workspace/mobile/bookings',params={'status':'upcoming','dateMonth':'2028-02'})
        calendar = client.get('/workspace/mobile/booking-calendar',params={'status':'upcoming','month':'2028-02'})
    assert listing.status_code == calendar.status_code == 200
    assert listing.json()['total'] == calendar.json()['total']


@pytest.mark.parametrize('params', [
    {'dateBasis':'unknown'}, {'dateDay':'2028-02-30'}, {'dateMonth':'2028-13'},
    {'dateDay':'2028-02-10','checkInDay':'2028-02-11'}, {'movement':'unknown'},
    {'dateDay':'2028-02-10','dateMonth':'2028-02'},
    {'checkInDay':'2028-02-10','checkInMonth':'2028-02'},
    {'dateMonth':'2028-02','checkInMonth':'2028-03'},
])
def test_invalid_filter_contracts_are_rejected(calendar_client,params):
    client, _ = calendar_client
    assert client.get('/workspace/mobile/bookings',params=params).status_code == 422


def test_invoice_notification_lookup_preserves_permission_and_property_scope(calendar_client):
    client, session = calendar_client
    assert client.get('/workspace/mobile/invoices',params={'invoiceId':'owned-invoice'}).status_code == 403
    session.permissions = ['hotel.finance.read']
    own = client.get('/workspace/mobile/invoices',params={'invoiceId':'owned-invoice'}).json()
    assert own['total'] == 1 and own['items'][0]['id'] == 'owned-invoice'
    foreign = client.get('/workspace/mobile/invoices',params={'invoiceId':'other-invoice'}).json()
    assert foreign['total'] == 0 and foreign['items'] == []
