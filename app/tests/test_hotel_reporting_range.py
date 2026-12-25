"""Six-month reads preserve period, currency, deduplication and bounded totals."""
import asyncio
from datetime import date, datetime, timedelta, UTC
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

from app.services.kalp_hotel import booking_report, mobile_metrics

START = date(2026, 6, 8)
END = date(2026, 12, 9)  # UI includes December 8.


@pytest.fixture
def reporting_store(monkeypatch):
    database = AsyncMongoMockClient()['six-month-report-fixture']
    monkeypatch.setattr(booking_report, 'get_settings', lambda: None)
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_a, **_k: database)
    monkeypatch.setattr(mobile_metrics, 'database', lambda _name: database)

    async def timezone(_name):
        return 'Asia/Kolkata', ZoneInfo('Asia/Kolkata')

    monkeypatch.setattr(mobile_metrics, 'timezone', timezone)
    return database


@pytest.mark.parametrize('days', [1, 93, 184, 185, 186])
def test_existing_and_six_month_windows_are_supported(reporting_store, days):
    async def scenario():
        end = START + timedelta(days=days)
        report = await booking_report.read_report(reporting_store.name, START, end)
        receipts = await mobile_metrics.receipts(reporting_store.name, START, end)
        assert report['days'] == len(report['daily']) == days
        assert report['endExclusive'] == receipts['endExclusive'] == end.isoformat()
        assert receipts['timezone'] == 'Asia/Kolkata'
    asyncio.run(scenario())


@pytest.mark.parametrize('days', [-1, 0, 187])
def test_out_of_bounds_windows_are_denied_before_reading(reporting_store, monkeypatch, days):
    def unexpected_read(*_a, **_k):
        raise AssertionError('Invalid period must not read the store')
    monkeypatch.setattr(booking_report, 'get_hotel_database', unexpected_read)
    monkeypatch.setattr(mobile_metrics, 'database', unexpected_read)

    async def scenario():
        end = START + timedelta(days=days)
        for function in (booking_report.read_report, mobile_metrics.receipts):
            with pytest.raises(HTTPException) as error:
                await function(reporting_store.name, START, end)
            assert error.value.status_code == 422
        with pytest.raises(HTTPException) as error:
            booking_report.summarize([], [], START, end)
        assert error.value.status_code == 422
    asyncio.run(scenario())


def test_six_month_report_counts_spanning_booking_once_and_clips_nights(reporting_store):
    async def scenario():
        await reporting_store['bookings'].insert_many([
            {'_id': 'spanning', 'checkIn': '2026-06-06', 'checkOut': '2026-12-10', 'status': 'confirmed'},
            {'_id': 'departure-boundary', 'checkIn': '2026-06-06', 'checkOut': '2026-06-08', 'status': 'checked_out'},
            {'_id': 'outside', 'checkIn': '2026-12-09', 'checkOut': '2026-12-10', 'status': 'confirmed'},
        ])
        report = await booking_report.read_report(reporting_store.name, START, END)
        assert report['summary']['bookings'] == 2
        assert report['summary']['arrivals'] == 0 and report['summary']['departures'] == 1
        assert report['summary']['committedRoomNights'] == 184
        assert sum(day['committedRoomNights'] for day in report['daily']) == 184
        assert [item['id'] for item in report['items']].count('spanning') == 1
    asyncio.run(scenario())


def test_six_month_receipts_preserve_local_boundaries_currency_and_advance_dedup(reporting_store):
    async def scenario():
        lower = datetime(2026, 6, 7, 18, 30, tzinfo=UTC)
        upper = datetime(2026, 12, 8, 18, 30, tzinfo=UTC)
        middle = datetime(2026, 9, 9, tzinfo=UTC)
        base = {'mode': 'recorded', 'kind': 'receipt', 'currency': 'INR', 'amountMinor': 1000}
        await reporting_store['hotel_finance_events'].insert_many([
            {**base, '_id': 'before', 'createdAt': lower - timedelta(seconds=1)},
            {**base, '_id': 'first', 'createdAt': lower},
            {**base, '_id': 'last', 'createdAt': upper - timedelta(seconds=1), 'kind': 'refund', 'amountMinor': 200},
            {**base, '_id': 'outside', 'createdAt': upper},
            {**base, '_id': 'gbp', 'createdAt': middle, 'currency': 'GBP', 'amountMinor': 700},
            {**base, '_id': 'allocated', 'createdAt': middle, 'amountMinor': 500, 'bookingAdvanceId': 'advance'},
            {**base, '_id': 'simulation', 'createdAt': middle, 'mode': 'simulation'},
            {**base, '_id': 'credit', 'createdAt': middle, 'kind': 'credit'},
        ])
        await reporting_store['hotel_booking_advances'].insert_one({'_id': 'advance', 'events': [
            {'createdAt': middle, 'amountMinor': 500, 'currency': 'INR'},
        ]})
        await reporting_store['hotel_source_advances'].insert_one({'_id': 'agent', 'events': [
            {'createdAt': middle, 'amountMinor': 300, 'currency': 'INR', 'collector': 'agent'},
        ]})
        report = await mobile_metrics.receipts(reporting_store.name, START, END)
        assert report['timezone'] == 'Asia/Kolkata'
        assert report['start'] == '2026-06-08' and report['endExclusive'] == '2026-12-09'
        assert report['totals'] == [
            {'currency': 'GBP', 'receiptsMinor': 700, 'refundsMinor': 0, 'netReceiptsMinor': 700},
            {'currency': 'INR', 'receiptsMinor': 1500, 'refundsMinor': 200, 'netReceiptsMinor': 1300},
        ]
        assert report['daily'][0]['date'] == '2026-06-08'
        assert report['daily'][-1]['date'] == '2026-12-08'
    asyncio.run(scenario())


class BoundedCollection:
    def __init__(self, rows): self.rows = rows
    def find(self, *_a, **_k): return self
    def limit(self, _limit): return self
    async def to_list(self, length): return self.rows[:length]


class BoundedDatabase(dict):
    def __getitem__(self, collection): return BoundedCollection(self.get(collection, []))


@pytest.mark.parametrize('collection', ['bookings', 'rooms'])
def test_booking_record_ceiling_still_denies_partial_reports(reporting_store, monkeypatch, collection):
    oversized = BoundedDatabase({collection: [{}] * 10001})
    monkeypatch.setattr(booking_report, 'get_hotel_database', lambda *_a, **_k: oversized)
    with pytest.raises(HTTPException) as error:
        asyncio.run(booking_report.read_report(reporting_store.name, START, END))
    assert error.value.status_code == 409


@pytest.mark.parametrize('case', ['ledger', 'booking-documents', 'source-documents', 'combined'])
def test_receipt_ceiling_still_denies_partial_totals(reporting_store, monkeypatch, case):
    rows = {'ledger': {'hotel_finance_events': [{}] * 10001},
            'booking-documents': {'hotel_booking_advances': [{}] * 10001},
            'source-documents': {'hotel_source_advances': [{}] * 10001},
            'combined': {'hotel_finance_events': [{}] * 5000,
                         'hotel_booking_advances': [{'events': [{}] * 5001}]}}[case]
    monkeypatch.setattr(mobile_metrics, 'database', lambda _name: BoundedDatabase(rows))
    with pytest.raises(HTTPException) as error:
        asyncio.run(mobile_metrics.receipts(reporting_store.name, START, END))
    assert error.value.status_code == 409


def test_exact_receipt_ceiling_remains_supported(reporting_store, monkeypatch):
    entry = {'createdAt': datetime(2026, 7, 1, tzinfo=UTC), 'kind': 'receipt',
             'mode': 'recorded', 'currency': 'INR', 'amountMinor': 1}
    records = BoundedDatabase({'hotel_finance_events': [dict(entry, _id=str(i)) for i in range(10000)]})
    monkeypatch.setattr(mobile_metrics, 'database', lambda _name: records)
    result = asyncio.run(mobile_metrics.receipts(reporting_store.name, START, END))
    assert result['totals'] == [{'currency': 'INR', 'receiptsMinor': 10000, 'refundsMinor': 0, 'netReceiptsMinor': 10000}]
