"""Two-year comparisons preserve civil coverage, canonical counts and scope."""
import asyncio
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from pydantic import ValidationError

from app.schemas.kalp_hotel.booking_report import BookingMonthlyReport
from app.services.kalp_hotel import booking_monthly_report as monthly, booking_report, hotel_settings
from app.tests.test_hotel_reporting_range import BoundedDatabase
from app.tests.test_hotel_floor_settings import setup


def stay(identity, arrive, leave, **values):
    return {'_id': identity, 'checkIn': arrive, 'checkOut': leave, 'status': 'confirmed', **values}


def month(result, key):
    return next(row for row in result['months'] if row['month'] == key)


def test_rolling_two_years_keeps_all_25_bins_and_partial_boundaries():
    start, end = date(2024, 12, 8), date(2026, 12, 9)
    result = monthly.summarize_months([], [], start, end)
    assert len(result['months']) == 25
    assert sum(row['days'] for row in result['months']) == (end - start).days
    assert result['months'][0]['start'] == start.isoformat()
    assert result['months'][-1]['endExclusive'] == end.isoformat()
    assert not result['months'][0]['completeMonth'] and not result['months'][-1]['completeMonth']
    assert all(row['completeMonth'] for row in result['months'][1:-1])
    assert month(result, '2025-12')['comparison']['reason'] == 'prior_coverage_missing'
    comparison = month(result, '2026-12')['comparison']
    assert comparison['available'] and comparison['previousStart'] == '2025-12-01'
    assert comparison['previousEndExclusive'] == '2025-12-09'
    assert comparison['metrics']['arrivals']['percentChange'] is None


def test_boundary_stay_counts_repeat_but_movements_and_nights_reconcile_without_period_sum():
    rows = [stay('crossing', '2025-01-31', '2025-02-02', bookingSourceId='source'),
            stay('departure-boundary', '2024-12-30', '2025-01-01'),
            stay('day-use', '2025-02-01', '2025-02-01', arrivalTime='09:00', departureTime='18:00',
                 bookingTimezone='Asia/Kolkata', roomNumber='101'),
            stay('invalid', 'bad', 'bad'), stay('enquiry', '2025-01-02', '2025-01-03', is_enquiry=True),
            stay('cancelled', '2025-01-02', '2025-01-03', status='cancelled'),
            stay('sample', '2025-01-02', '2025-01-03', sampleData=True),
            stay('unknown', '2025-01-02', '2025-01-03', status='future-status')]
    start, end = date(2025, 1, 1), date(2025, 3, 1)
    result = monthly.summarize_months(rows, [], start, end, sources=[{'_id': 'source', 'name': 'Archived', 'active': False}])
    daily = booking_report.summarize(rows, [], start, end)
    assert result['invalidDateRecords'] == 1
    for field in ('arrivals', 'departures', 'committedRoomNights', 'pendingRoomNights'):
        assert sum(row['metrics'][field] for row in result['months']) == daily['summary'][field]
    assert [row['metrics']['eligibleBookings'] for row in result['months']] == [2, 2]
    assert sum(row['metrics']['arrivals'] for row in result['months']) == 2
    assert month(result, '2025-01')['metrics']['averageStayNights'] == 2
    assert month(result, '2025-02')['metrics']['averageStayNights'] == 0
    source = next(row for row in result['months'][0]['bookingSources']['items'] if row['sourceId'] == 'source')
    assert source['sourceState'] == 'archived'
    assert 'items' not in result and 'summary' not in result  # No misleading unique-period sum.


def test_yoy_recomputes_matching_partial_coverage_and_allows_negative_and_zero_changes():
    rows = [stay('before-prior-slice', '2025-12-01', '2025-12-03'),
            stay('prior-included', '2025-12-08', '2025-12-11'),
            stay('prior-after-slice', '2025-12-20', '2025-12-23'),
            stay('current', '2026-12-08', '2026-12-10')]
    result = monthly.summarize_months(rows, [], date(2025, 12, 1), date(2026, 12, 10))
    comparison = month(result, '2026-12')['comparison']
    assert comparison['previousEndExclusive'] == '2025-12-10'
    assert comparison['metrics']['arrivals'] == {'current': 1, 'previous': 2, 'delta': -1, 'percentChange': -50.0}
    assert comparison['metrics']['committedRoomNights']['previous'] == 4
    assert comparison['metrics']['averageStayNights'] == {'current': 2.0, 'previous': 2.5, 'delta': -0.5, 'percentChange': -20.0}
    assert comparison['metrics']['pendingRoomNights']['percentChange'] is None


def test_leap_month_and_nonleap_month_matching_days():
    result = monthly.summarize_months([], [], date(2023, 2, 1), date(2024, 3, 1))
    assert month(result, '2024-02')['comparison']['reason'] == 'calendar_day_unmatched'
    result = monthly.summarize_months([stay('leap-only', '2024-02-29', '2024-03-01')], [], date(2024, 2, 1), date(2025, 3, 1))
    comparison = month(result, '2025-02')['comparison']
    assert comparison['available']
    assert comparison['previousEndExclusive'] == '2024-02-29'
    assert comparison['metrics']['arrivals']['previous'] == 0


@pytest.mark.parametrize('days', [1, 186, 731, 732])
def test_supported_day_bounds(days):
    start = date(2024, 1, 1)
    assert sum((b - a).days for a, b in monthly.month_windows(start, start + timedelta(days=days))) == days


@pytest.mark.parametrize('start,end', [
    (date(2024, 1, 1), date(2024, 1, 1)), (date(2024, 1, 2), date(2024, 1, 1)),
    (date(2024, 1, 1), date(2024, 1, 1) + timedelta(days=733)),
    (date(2025, 1, 31), date(2027, 2, 2)),  # 732 days but 26 distinct calendar bins.
])
def test_invalid_bounds_fail_before_store_or_profile_reads(monkeypatch, start, end):
    async def unexpected(*_args): raise AssertionError('No store read for an invalid interval')
    monkeypatch.setattr(hotel_settings, 'get_first', unexpected)
    monkeypatch.setattr(booking_report, 'load_report_data', unexpected)
    with pytest.raises(HTTPException) as error:
        asyncio.run(monthly.read_monthly_report('fixture', start, end))
    assert error.value.status_code == 422


@pytest.fixture
def monthly_store(monkeypatch):
    db = AsyncMongoMockClient()['monthly-fixture']
    monkeypatch.setattr(booking_report, 'get_settings', lambda: None)
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_a, database_name: db.client[database_name])
    async def profile(_name): return {'timezone': 'Asia/Kolkata'}
    monkeypatch.setattr(hotel_settings, 'get_first', profile)
    return db


def test_one_bounded_read_and_server_local_anchor_without_guest_or_financial_output(monthly_store, monkeypatch):
    original = booking_report.load_report_data
    calls = []
    async def load(name):
        calls.append(name)
        return await original(name)
    monkeypatch.setattr(booking_report, 'load_report_data', load)
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None): return cls(2026, 12, 7, 19, 0, tzinfo=UTC)
    monkeypatch.setattr(monthly, 'datetime', FrozenDateTime)
    async def scenario():
        await monthly_store['bookings'].insert_one(stay('private', '2026-12-01', '2026-12-03',
            guestName='PRIVATE GUEST', bookingRef='PRIVATE REF', currency='INR', grandTotal=9999,
            createdAt=datetime(2026, 12, 8, tzinfo=UTC), bookingSourceId='source'))
        await monthly_store['hotel_booking_sources'].insert_one({'_id': 'source', 'name': 'Own source'})
        await monthly_store.client['foreign']['hotel_booking_sources'].insert_one({'_id': 'source', 'name': 'FOREIGN SOURCE'})
        report = await monthly.read_monthly_report(monthly_store.name, date(2024, 12, 8), date(2026, 12, 9))
        assert calls == [monthly_store.name]
        assert report['timezone'] == 'Asia/Kolkata' and report['asOf'] == '2026-12-08'
        assert report['generatedAt'] == '2026-12-07T19:00:00+00:00'
        assert month(report, '2026-12')['metrics']['arrivals'] == 1
        assert all(text not in str(report) for text in ('PRIVATE GUEST', 'PRIVATE REF', 'FOREIGN SOURCE', 'grandTotal', '9999', 'INR'))
        BookingMonthlyReport.model_validate(report)
        bad = deepcopy(report)
        bad['months'][-1]['comparison']['metrics']['arrivals']['delta'] = 77
        with pytest.raises(ValidationError): BookingMonthlyReport.model_validate(bad)
        bad = deepcopy(report)
        bad['months'].pop(2)
        with pytest.raises(ValidationError): BookingMonthlyReport.model_validate(bad)
    asyncio.run(scenario())


@pytest.mark.parametrize('collection', ['bookings', 'rooms', 'hotel_booking_sources', 'hotel_reservation_groups'])
def test_shared_record_caps_fail_without_partial_months(monkeypatch, monthly_store, collection):
    rows = {'bookings': [stay('one', '2026-12-01', '2026-12-03', bookingSourceId='source', groupId='group')]}
    rows[collection] = [{'_id': str(i)} for i in range(10001)]
    db = BoundedDatabase(rows)
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_a, **_k: db)
    with pytest.raises(HTTPException) as error:
        asyncio.run(monthly.read_monthly_report('fixture', date(2024, 12, 8), date(2026, 12, 9)))
    assert error.value.status_code == 409


@pytest.mark.parametrize('profile,reason', [({}, 'missing_configuration'), ({'timezone': ''}, 'missing_configuration'),
                                         ({'timezone': 'Not/AZone'}, 'invalid_configuration')])
def test_timezone_configuration_is_actionable_and_never_defaults_to_utc(monkeypatch, profile, reason):
    async def get(_name): return profile
    monkeypatch.setattr(hotel_settings, 'get_first', get)
    with pytest.raises(HTTPException) as error:
        asyncio.run(monthly.read_monthly_report('fixture', date(2026, 1, 1), date(2026, 2, 1)))
    assert error.value.status_code == 409
    assert error.value.detail['reason'] == reason
    assert error.value.detail['field'] == 'localization.timezone'
    assert 'Business Profile' in error.value.detail['nextAction']


def test_monthly_alias_contract_denies_foreign_and_unauthorized_scopes(client):
    headers, db, _ = setup(client, 'monthly-report-http')
    db['hotel_settings'].insert_one({'_id': 'profile', 'timezone': 'Asia/Kolkata'})
    db['bookings'].insert_one(stay('one', '2026-12-01', '2026-12-03'))
    params = {'start': '2024-12-08', 'end': '2026-12-09'}
    for prefix in ('/hotel',):
        response = client.get(prefix + '/reports/bookings/monthly', headers=headers, params=params)
        assert response.status_code == 200, response.text
        assert response.headers['Cache-Control'] == 'private, no-store'
        assert response.json()['contractVersion'] == 'hotel.booking-monthly.v1'
        assert len(response.json()['months']) == 25
    assert client.get('/hotel/reports/bookings/monthly', params=params).status_code in (401, 403)
    assert client.get('/hotel/reports/bookings/monthly', headers=headers | {'x-tenant-db': 'foreign'}, params=params).status_code == 403
    shape = client.app.openapi()['paths']['/hotel/reports/bookings/monthly']['get']['responses']['200']['content']['application/json']['schema']
    assert shape['$ref'].endswith('/BookingMonthlyReport')


def test_profile_read_failure_is_not_relabelled_as_missing_configuration(monkeypatch):
    async def unavailable(_name):
        raise HTTPException(503, hotel_settings.timezone_issue('HOTEL_PROFILE_UNAVAILABLE', 'dependency_unavailable',
                            'Business settings could not be loaded.', 'Reload Business Profile.'))
    monkeypatch.setattr(hotel_settings, 'get_first', unavailable)
    with pytest.raises(HTTPException) as error:
        asyncio.run(monthly.read_monthly_report('fixture', date(2026, 1, 1), date(2026, 2, 1)))
    assert error.value.status_code == 503 and error.value.detail['reason'] == 'dependency_unavailable'
