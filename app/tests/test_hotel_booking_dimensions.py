"""Recorded dimensions reconcile without guessing purpose or historical capacity."""
import asyncio
from copy import deepcopy
from datetime import date, timedelta

import pytest
from bson import ObjectId
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from pydantic import ValidationError

from app.schemas.kalp_hotel.booking_report import BookingReportResponse, RoomTypeBreakdown, VisitPurposeBreakdown
from app.services.kalp_hotel import booking_report, booking_monthly_report
from app.tests.test_hotel_reporting_range import BoundedDatabase

START, END = date(2026, 12, 1), date(2026, 12, 5)


def stay(identity, **changes):
    return {'_id': identity, 'checkIn': '2026-12-01', 'checkOut': '2026-12-03', 'status': 'confirmed', **changes}


def item(report, dimension, field, identity):
    return next(row for row in report[dimension]['items'] if row[field] == identity)


def test_dimensions_share_eligibility_daily_weekday_and_arrival_cohort():
    rows = [stay('suite', roomTypeId='suite', visitPurpose='conference'),
            stay('pending', room_type_id='suite', visit_purpose='event', status='draft', checkIn='2026-12-02', checkOut='2026-12-06'),
            stay('unknown', roomTypeId='deleted', roomTypeName='Saved old type'),
            stay('legacy', roomTypeName='Suite', bookingSource='Company', specialRequests='wedding'),
            stay('day-use', roomTypeId='suite', visitPurpose='business', checkOut='2026-12-01',
                 arrivalTime='09:00', departureTime='17:00', bookingTimezone='Asia/Kolkata', roomNumber='101'),
            stay('cancelled', visitPurpose='leisure', roomTypeId='suite', status='cancelled'),
            stay('unknown-status', visitPurpose='leisure', status='unknown'),
            stay('enquiry', visitPurpose='leisure', isEnquiry=True), stay('test', visitPurpose='leisure', is_test=True),
            stay('invalid', visitPurpose='leisure', checkIn='invalid')]
    report = booking_report.summarize(rows, [], START, END, room_types=[{'_id': 'suite', 'roomName': 'Current Suite'}])
    assert report['roomTypes']['totals'] == report['visitPurposes']['totals'] == report['bookingSources']['totals']
    assert report['roomTypes']['totals']['eligibleBookings'] == 5
    suite = item(report, 'roomTypes', 'roomTypeId', 'suite')
    assert suite['name'] == 'Current Suite' and suite['roomTypeState'] == 'resolved'
    assert (suite['eligibleBookings'], suite['arrivals'], suite['departures'], suite['committedRoomNights'], suite['pendingRoomNights']) == (3, 3, 2, 2, 3)
    assert suite['arrivalBookedNights'] == 6 and suite['averageStayNights'] == 2
    assert [row['arrivals'] for row in suite['weekdayArrivals']] == [0, 2, 1, 0, 0, 0, 0]
    assert len(suite['daily']) == 4 and suite['daily'][0]['arrivals'] == 2 and suite['daily'][0]['departures'] == 1
    for dimension in ('roomTypes', 'visitPurposes'):
        for field in ('eligibleBookings', 'arrivals', 'departures', 'committedRoomNights', 'pendingRoomNights', 'arrivalBookedNights'):
            assert sum(row[field] for row in report[dimension]['items']) == report['bookingSources']['totals'][field]
    assert item(report, 'roomTypes', 'roomTypeId', 'deleted')['name'] == 'Saved old type'
    assert item(report, 'roomTypes', 'roomTypeId', None)['eligibleBookings'] == 1  # Label alone never creates identity.
    assert item(report, 'visitPurposes', 'key', 'unassigned')['eligibleBookings'] == 2  # Neither company nor note is a purpose.
    assert not any(row['visitPurpose'] == 'leisure' for row in report['visitPurposes']['items'])
    BookingReportResponse.model_validate(report)


def test_unknown_saved_purpose_is_distinct_and_ambiguous_saved_type_label_is_not_chosen():
    report = booking_report.summarize([
        stay('one', visitPurpose='PRIVATE FREE TEXT', roomTypeId='gone', roomTypeName='One'),
        stay('two', roomTypeId='gone', roomTypeName='Two'),
    ], [], START, END)
    assert item(report, 'roomTypes', 'roomTypeId', 'gone')['name'] == 'Unknown room type'
    unknown = item(report, 'visitPurposes', 'key', 'unrecognized')
    assert unknown['visitPurpose'] is None and unknown['recordingState'] == 'unrecognized' and unknown['eligibleBookings'] == 1
    assert item(report, 'visitPurposes', 'key', 'unassigned')['eligibleBookings'] == 1
    assert 'PRIVATE FREE TEXT' not in str(report)


def test_daily_cell_ceiling_withholds_whole_pattern_without_losing_totals():
    end = START + timedelta(days=100)
    rows = [stay(str(i), roomTypeId=str(i)) for i in range(99)]
    allowed = booking_report.summarize(rows, [], START, end)['roomTypes']
    assert allowed['dailyAvailable'] and sum(len(row['daily']) for row in allowed['items']) == 10000
    denied = booking_report.summarize(rows + [stay('100', roomTypeId='100')], [], START, end)['roomTypes']
    assert denied['dailyAvailable'] is False and denied['dailyUnavailableReason'] == 'cell_limit'
    assert denied['totals']['eligibleBookings'] == 100 and denied['totals']['committedRoomNights'] == 200
    assert all(not row['daily'] and len(row['weekdayArrivals']) == 7 for row in denied['items'])


def test_dimension_contract_rejects_drift_and_partial_daily_patterns():
    report = booking_report.summarize([stay('one', roomTypeId='suite', visitPurpose='business')], [], START, END)
    bad = deepcopy(report['roomTypes'])
    bad['items'][0]['weekdayArrivals'][0]['arrivals'] += 1
    with pytest.raises(ValidationError): RoomTypeBreakdown.model_validate(bad)
    bad = deepcopy(report['roomTypes'])
    bad['dailyAvailable'], bad['dailyUnavailableReason'] = False, 'cell_limit'
    with pytest.raises(ValidationError): RoomTypeBreakdown.model_validate(bad)
    bad = deepcopy(report['visitPurposes'])
    bad['items'][0]['eligibleBookings'] += 1
    with pytest.raises(ValidationError): VisitPurposeBreakdown.model_validate(bad)
    bad = deepcopy(report['roomTypes'])
    bad['items'][-1]['daily'].pop()  # An all-zero bucket still needs every civil date.
    with pytest.raises(ValidationError): RoomTypeBreakdown.model_validate(bad)


def test_room_type_lookup_uses_selected_database_and_legacy_alias(monkeypatch):
    mongo = AsyncMongoMockClient()
    monkeypatch.setattr(booking_report, 'get_settings', lambda: None)
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_a, database_name: mongo[database_name])
    async def scenario():
        own, foreign = mongo['dimension-own'], mongo['dimension-foreign']
        identity = ObjectId()
        await own['room_types'].insert_one({'_id': identity, 'id': 'legacy-type', 'roomName': 'Owned Suite'})
        await foreign['room_types'].insert_one({'_id': identity, 'id': 'legacy-type', 'roomName': 'FOREIGN SECRET'})
        await own['bookings'].insert_one(stay('one', room_type_id='legacy-type', visit_purpose='family_visit'))
        report = await booking_report.read_report(own.name, START, END)
        assert item(report, 'roomTypes', 'roomTypeId', 'legacy-type')['name'] == 'Owned Suite'
        assert item(report, 'visitPurposes', 'key', 'family_visit')['eligibleBookings'] == 1
        assert 'FOREIGN SECRET' not in str(report)
    asyncio.run(scenario())


def test_room_type_catalog_cap_and_ambiguous_identity_fail_honestly(monkeypatch):
    db = BoundedDatabase({'bookings': [stay('one', roomTypeId='suite')],
                          'room_types': [{'_id': str(i)} for i in range(10001)]})
    monkeypatch.setattr(booking_report, 'get_settings', lambda: None)
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_a, **_k: db)
    with pytest.raises(HTTPException) as error: asyncio.run(booking_report.read_report('fixture', START, END))
    assert error.value.status_code == 409
    identity = ObjectId()
    with pytest.raises(HTTPException) as error:
        booking_report.summarize([stay('one', roomTypeId=str(identity))], [], START, END,
            room_types=[{'_id': identity, 'roomName': 'One'}, {'_id': str(identity), 'roomName': 'Two'}])
    assert error.value.status_code == 409


def test_monthly_dimensions_reconcile_boundary_stays_without_changing_comparison():
    rows = [stay('spanning', checkIn='2026-11-30', checkOut='2026-12-03', roomTypeId='suite', visitPurpose='transit')]
    result = booking_monthly_report.summarize_months(rows, [], date(2025, 11, 1), END)
    november = next(row for row in result['months'] if row['month'] == '2026-11')
    december = result['months'][-1]
    for row in (november, december):
        assert row['roomTypes']['totals'] == row['visitPurposes']['totals'] == row['metrics']
        assert row['comparison']['available']
    assert november['metrics']['arrivals'] == 1 and december['metrics']['arrivals'] == 0
    assert november['metrics']['committedRoomNights'] + december['metrics']['committedRoomNights'] == 3


def test_monthly_daily_patterns_have_one_combined_payload_ceiling():
    end = START + timedelta(days=100)
    rows = [stay(str(i), roomTypeId=str(i), checkOut=end.isoformat()) for i in range(100)]
    result = booking_monthly_report.summarize_months(rows, [], START, end)
    assert all(row['roomTypes']['dailyAvailable'] is False and row['roomTypes']['dailyUnavailableReason'] == 'cell_limit' for row in result['months'])
    assert all(not item['daily'] for row in result['months'] for item in row['roomTypes']['items'])
    assert sum(row['metrics']['committedRoomNights'] for row in result['months']) == 10000
