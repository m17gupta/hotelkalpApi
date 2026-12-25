"""Source identity is recorded provenance, never inferred marketing attribution."""
import asyncio
from copy import deepcopy
from datetime import date

import pytest
from bson import ObjectId
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from pydantic import ValidationError

from app.schemas.kalp_hotel.booking_report import BookingReportAnalytics
from app.services.kalp_hotel import booking_report

START, END = date(2027, 4, 1), date(2027, 5, 1)


def booking(identity, source=None, **changes):
    return {'_id': identity, 'checkIn': '2027-04-10', 'checkOut': '2027-04-13',
            'status': 'confirmed', 'bookingSourceId': source, **changes}


def source_row(report, identity):
    return next(row for row in report['bookingSources']['items'] if row['sourceId'] == identity)


def test_sources_reconcile_status_filters_full_arrival_cohort_and_weekdays():
    sources = [{'_id': 'direct', 'name': 'Direct', 'active': True},
               {'_id': 'archived', 'name': 'Renamed agency', 'active': False}]
    rows = [booking('arrive', 'direct'),
            booking('span', 'direct', checkIn='2027-03-30', checkOut='2027-05-02', status='checked_out'),
            booking('pending', 'archived', checkIn='2027-04-15', checkOut='2027-04-17', status='pending', bookingSource='Old agency'),
            booking('unassigned', checkOut='2027-04-12', bookingSource='Direct'),
            booking('gone', 'deleted', checkIn='2027-04-25', checkOut='2027-04-28', bookingSource='Historical agency'),
            booking('builtin', 'builtin:ta', checkIn='2027-04-20', checkOut='2027-04-21'),
            booking('day-use', 'direct', checkIn='2027-04-12', checkOut='2027-04-12', arrivalTime='10:00',
                    departureTime='18:00', bookingTimezone='Asia/Kolkata', roomNumber='101'),
            booking('cancelled', 'direct', status='cancelled'), booking('unknown', 'direct', status='future-state'),
            booking('enquiry', 'direct', isEnquiry=True), booking('old-enquiry', 'direct', is_enquiry=True),
            booking('sample', 'direct', isTest=True), booking('invalid', 'direct', checkOut='invalid')]
    result = booking_report.summarize(rows, [], START, END, sources=sources)
    totals = result['bookingSources']['totals']
    assert totals == {'eligibleBookings': 7, 'arrivals': 6, 'departures': 6, 'committedRoomNights': 39,
                      'pendingRoomNights': 2, 'arrivalBookedNights': 11, 'averageStayNights': 1.83}
    assert totals['eligibleBookings'] == result['summary']['bookings'] - result['summary']['cancelledOrRejected'] - result['summary']['unknownStatus']
    for field in ('arrivals', 'departures', 'committedRoomNights', 'pendingRoomNights'):
        assert totals[field] == result['summary'][field] == sum(row[field] for row in result['daily'])
    assert source_row(result, 'direct')['averageStayNights'] == 1.5  # Not 33 clipped nights / 2 arrivals.
    assert source_row(result, 'archived')['sourceState'] == 'archived'
    assert source_row(result, 'archived')['name'] == 'Renamed agency'
    assert source_row(result, 'deleted')['sourceState'] == 'unresolved'
    assert source_row(result, 'deleted')['name'] == 'Historical agency'
    assert source_row(result, 'builtin:ta')['name'] == 'TA'
    assert source_row(result, None)['key'] == 'unassigned'
    assert source_row(result, None)['eligibleBookings'] == 1  # A label cannot create a source ID.
    assert [row['arrivals'] for row in result['weekdayArrivals']['items']] == [1, 1, 0, 1, 0, 2, 1]
    assert result['weekdayArrivals']['totalArrivals'] == 6
    assert result['occasions']['available'] is False and result['occasions']['reason'] == 'not_recorded'


def test_arrival_cohort_uses_full_stay_beyond_report_end_and_no_arrivals_is_null():
    result = booking_report.summarize([
        booking('outside-arrival', 'span', checkIn='2027-03-01', checkOut='2027-05-10'),
        booking('inside-arrival', 'new', checkIn='2027-04-30', checkOut='2027-05-04'),
    ], [], START, END)
    assert source_row(result, 'span')['averageStayNights'] is None
    assert source_row(result, 'new')['committedRoomNights'] == 1
    assert source_row(result, 'new')['arrivalBookedNights'] == 4
    assert result['bookingSources']['totals']['averageStayNights'] == 4
    empty = booking_report.summarize([], [], START, END)
    assert source_row(empty, None)['eligibleBookings'] == 0
    assert empty['bookingSources']['totals']['averageStayNights'] is None
    assert len(empty['daily']) == 30 and all(row['arrivals'] == row['departures'] == 0 for row in empty['daily'])


@pytest.mark.parametrize('status', ['cancelled', 'canceled', 'rejected', 'no-show', 'unexpected'])
def test_ineligible_status_never_appears_in_source_movements(status):
    report = booking_report.summarize([booking('excluded', 'direct', status=status)], [], START, END)
    assert report['summary']['bookings'] == 1
    assert report['bookingSources']['totals']['eligibleBookings'] == 0
    assert report['weekdayArrivals']['totalArrivals'] == 0


def test_unresolved_labels_do_not_merge_ids_or_pick_an_arbitrary_conflicting_name():
    report = booking_report.summarize([
        booking('one', 'id-a', bookingSource='Shared name'), booking('two', 'id-b', bookingSource='Shared name'),
        booking('three', 'id-a', bookingSource='Different name'),
    ], [], START, END)
    assert source_row(report, 'id-a')['name'] == 'Unknown source'
    assert source_row(report, 'id-b')['name'] == 'Shared name'
    assert source_row(report, 'id-a')['key'] != source_row(report, 'id-b')['key']


def test_persisted_sources_resolve_only_in_selected_database_and_keep_legacy_ids(monkeypatch):
    mongo = AsyncMongoMockClient()
    monkeypatch.setattr(booking_report, 'get_settings', lambda: None)
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_a, database_name: mongo[database_name])
    identity = ObjectId()

    async def scenario():
        own, foreign = mongo['source-own'], mongo['source-foreign']
        await own['hotel_booking_sources'].insert_one({'_id': identity, 'name': 'Owned source', 'active': False})
        await foreign['hotel_booking_sources'].insert_one({'_id': identity, 'name': 'FOREIGN PRIVATE SOURCE', 'active': True})
        await own['bookings'].insert_one({'_id': 'legacy', 'check_in': '2027-04-10', 'check_out': '2027-04-12',
                                         'status': 'confirmed', 'booking_source_id': str(identity), 'booking_source': 'Saved name'})
        report = await booking_report.read_report(own.name, START, END)
        row = source_row(report, str(identity))
        assert row['name'] == 'Owned source' and row['sourceState'] == 'archived'
        assert row['committedRoomNights'] == 2
        assert 'FOREIGN' not in str(report)
    asyncio.run(scenario())


def test_ambiguous_catalog_identity_fails_instead_of_arbitrary_resolution():
    identity = ObjectId()
    with pytest.raises(HTTPException) as error:
        booking_report.summarize([booking('one', str(identity))], [], START, END,
            sources=[{'_id': identity, 'name': 'One'}, {'_id': str(identity), 'name': 'Two'}])
    assert error.value.status_code == 409


def test_source_catalog_ceiling_denies_partial_totals(monkeypatch):
    from app.tests.test_hotel_reporting_range import BoundedDatabase
    database = BoundedDatabase({
        'bookings': [booking('one', 'direct')],
        'hotel_booking_sources': [{'_id': str(index), 'name': 'Fixture'} for index in range(10001)],
    })
    monkeypatch.setattr(booking_report, 'get_settings', lambda: None)
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_a, **_k: database)
    with pytest.raises(HTTPException) as error:
        asyncio.run(booking_report.read_report('fixture', START, END))
    assert error.value.status_code == 409


def test_additive_contract_validates_row_reconciliation_and_denominator():
    report = booking_report.summarize([booking('one')], [], START, END)
    BookingReportAnalytics.model_validate(report)
    bad = deepcopy(report)
    bad['bookingSources']['items'][0]['arrivals'] += 1
    with pytest.raises(ValidationError): BookingReportAnalytics.model_validate(bad)
    bad = deepcopy(report)
    bad['bookingSources']['totals']['averageStayNights'] = 99
    with pytest.raises(ValidationError): BookingReportAnalytics.model_validate(bad)


def test_daily_departure_boundary_and_day_use_reconcile_with_weekdays():
    report = booking_report.summarize([
        booking('departure', checkIn='2027-03-30', checkOut='2027-04-01', status='checked_out'),
        booking('day-use', checkIn='2027-04-01', checkOut='2027-04-01', arrivalTime='10:00', departureTime='18:00',
                bookingTimezone='Asia/Kolkata', roomNumber='101'),
    ], [], START, END)
    assert report['daily'][0] == {'date': '2027-04-01', 'committedRoomNights': 0, 'pendingRoomNights': 0, 'arrivals': 1, 'departures': 2}
    assert report['summary']['arrivals'] == sum(row['arrivals'] for row in report['daily']) == report['weekdayArrivals']['totalArrivals']
    assert report['summary']['departures'] == sum(row['departures'] for row in report['daily']) == 2


def test_source_contract_preserves_old_report_fields_and_scope_guards(client):
    from app.tests.test_hotel_floor_settings import setup
    headers, database, _ = setup(client, 'source-report-http')
    database['hotel_booking_sources'].insert_one({'_id': 'direct', 'name': 'Direct fixture', 'active': True})
    database['bookings'].insert_one(booking('source-report-booking', 'direct'))
    params = {'start': START.isoformat(), 'end': END.isoformat()}
    for prefix in ('/hotel',):
        response = client.get(prefix + '/reports/bookings', headers=headers, params=params)
        assert response.status_code == 200, response.text
        report = response.json()
        assert report['summary']['bookings'] == 1 and report['items'][0]['source'] == 'Hotel'
        assert report['bookingSources']['contractVersion'] == 'hotel.booking-sources.v1'
        assert report['daily'][9]['arrivals'] == 1
        assert report['propertyId'] is None and report['generatedAt']
    assert client.get('/hotel/reports/bookings', params=params).status_code in (401, 403)
    assert client.get('/hotel/reports/bookings', headers=headers | {'x-tenant-db': 'foreign'}, params=params).status_code == 403
    schema = client.app.openapi()
    shape = schema['paths']['/hotel/reports/bookings']['get']['responses']['200']['content']['application/json']['schema']
    assert shape['$ref'].endswith('/BookingReportResponse')
    assert schema['components']['schemas']['BookingReportResponse']['additionalProperties'] is True
