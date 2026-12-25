"""Mobile projections retain the same reservation/finance separation as Hotel."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.api.routes.kalp_hotel.mobile_operations import router
from app.core.security import get_current_session
from app.services.kalp_hotel import mobile_operations
from app.services.kalp_hotel.finance_ledger import summarize
from fastapi import HTTPException
from datetime import datetime, date, UTC
from zoneinfo import ZoneInfo
from app.services.kalp_hotel.mobile_metrics import summarize_receipts, current_occupancy


@pytest.mark.parametrize('snapshot', [
    {}, {'data': None}, {'data': []}, {'data': {'invoice': None}},
    {'html': '<p>Fixture invoice</p>', 'data': {'currency': {'code': 'GBP'}, 'invoice': {
        'client': {'name': 'Fixture company'}, 'totals': {'total_payable': 12.50},
    }}},
])
def test_finance_only_can_list_manual_invoices_without_guest_invoice_access(snapshot):
    mongo = pytest.importorskip('mongomock_motor').AsyncMongoMockClient()
    db = mongo['fixture_hotel']
    async def seed():
        for identity, kind in [('manual', 'manual'), ('group', 'group'), ('booking', 'booking'), ('combined', 'bookings'), ('sample', 'manual')]:
            # Retain metadata-only legacy records as well as complete snapshots.
            await db['hotel_invoices'].insert_one({
                '_id': identity, 'sourceType': kind, 'status': 'issued',
                'number': 'INV-' + identity, 'isTest': identity == 'sample',
                **snapshot,
            })
    asyncio.run(seed())
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(tenant_db_name='fixture_hotel', permissions=['hotel.finance.read', 'hotel.finance.manage'])
    with patch.object(mobile_operations, 'database', return_value=db), TestClient(app) as http:
        response = http.get('/workspace/mobile/invoices')
        assert response.status_code == 200
        assert response.headers['cache-control'] == 'private, no-store'
        assert response.json()['total'] == 1
        assert response.json()['items'][0]['id'] == 'manual'
        row = response.json()['items'][0]
        if snapshot.get('html'):
            assert row['total'] == 12.50 and row['currency'] == 'GBP'
            assert row['payer'] == 'Fixture company' and row['documentAvailable'] is True
        else:
            assert row['total'] is None and row['currency'] is None and row['payer'] is None
            assert row['documentAvailable'] is False and row['unavailableReason']
        assert row['url'] == '/hotel/invoices/manual'
        assert http.get('/workspace/mobile/bookings/booking/reminder').status_code == 403
        assert http.post('/workspace/mobile/bookings/booking/issue-invoice', json={}).status_code == 403


def test_finance_summary_preserves_the_issued_currency():
    invoice = {'_id': 'fixture', 'number': 'FIXTURE', 'sourceHash': 'fixture-hash', 'data': {'currency': {'code': 'GBP'}, 'invoice': {'totals': {'total_payable': 12.50}}}}
    receipt = {'currency': 'GBP', 'mode': 'recorded', 'kind': 'receipt', 'amountMinor': 500}
    result = summarize(invoice, [receipt])
    assert result['currency'] == 'GBP' and result['balanceMinor'] == 750
    with pytest.raises(HTTPException) as invalid:
        summarize(invoice, [{**receipt, 'currency': 'USD'}])
    assert invalid.value.status_code == 409


@pytest.mark.parametrize('snapshot', [
    {}, {'data': None}, {'data': []}, {'data': {'invoice': None}},
    {'data': {'invoice': {'totals': {'total_payable': 125}}}},
    {'data': {'currency': {'code': 'GBP'}, 'invoice': {'totals': {}}}},
    {'data': {'currency': {'code': 'GBP'}, 'invoice': {'totals': {'total_payable': 'NaN'}}}},
])
def test_legacy_invoice_payment_is_unknown_without_saved_amount_and_currency(snapshot):
    from app.api.routes.kalp_hotel import reservation_groups
    from app.services.kalp_hotel import finance_ledger
    mongo = pytest.importorskip('mongomock_motor').AsyncMongoMockClient()
    db = mongo['legacy_invoice_fixture']
    asyncio.run(db['hotel_invoices'].insert_one({'_id': 'legacy', 'sourceType': 'manual', 'status': 'issued', **snapshot}))
    app = FastAPI(); app.include_router(reservation_groups.router, prefix='/hotel')
    session = SimpleNamespace(tenant_db_name='legacy_invoice_fixture', permissions=['hotel.finance.read', 'hotel.reservations.read'])
    app.dependency_overrides[get_current_session] = lambda: session
    with patch.object(reservation_groups.invoices, 'database', return_value=db), \
            patch.object(finance_ledger, 'read', side_effect=AssertionError('Incomplete invoice must not invent ledger inputs')), TestClient(app) as http:
        response = http.get('/hotel/invoices/legacy/payment-summary')
        assert response.status_code == 200 and response.headers['cache-control'] == 'private, no-store'
        result = response.json()
        assert result['status'] == 'unrecorded'
        assert result['totalMinor'] is None and result['paidMinor'] is None and result['balanceMinor'] is None
        assert result['matchesDocumentCharges'] is None and result['sources'] == []
        assert result['basis'] and result['asOf']
        session.permissions = ['hotel.finance.read']
        assert http.get('/hotel/invoices/legacy/payment-summary').status_code == 403
    assert asyncio.run(db['hotel_finance_events'].count_documents({})) == 0


def test_issued_invoice_without_payment_events_does_not_infer_paid_or_balance():
    from unittest.mock import AsyncMock
    from app.services.kalp_hotel import finance_ledger, invoice_selection
    invoice = {'_id': 'fixture', 'number': 'FIXTURE', 'status': 'issued', 'sourceHash': 'fixture-hash',
               'data': {'currency': {'code': 'GBP'}, 'invoice': {'totals': {'total_payable': 12.50}}}}
    ledger = {'summary': summarize(invoice, []), 'events': []}
    with patch.object(finance_ledger, 'read', new=AsyncMock(return_value=ledger)):
        result = asyncio.run(invoice_selection.payment_summary('fixture_hotel', invoice))
    assert result['status'] == 'unrecorded' and result['totalMinor'] == 1250
    assert result['currency'] == 'GBP' and result['paidMinor'] is None and result['balanceMinor'] is None


def test_receipts_use_local_event_dates_and_do_not_double_count_allocated_advances():
    when=datetime(2026,11,2,20,0,tzinfo=UTC)
    advance={'createdAt':when,'amountMinor':1000,'currency':'INR'}
    ledger=[{**advance,'kind':'receipt','mode':'recorded','bookingAdvanceId':'same-advance'},
            {**advance,'kind':'receipt','mode':'recorded','amountMinor':500},
            {**advance,'kind':'refund','mode':'recorded','amountMinor':200},
            {**advance,'kind':'credit','mode':'recorded','amountMinor':300},
            {**advance,'kind':'receipt','mode':'simulation'},
            {**advance,'kind':'receipt','mode':'recorded','currency':'GBP','amountMinor':700}]
    result=summarize_receipts(ledger,[advance],date(2026,11,3),date(2026,11,4),ZoneInfo('Asia/Kolkata'))
    assert result['totals']==[{'currency':'GBP','receiptsMinor':700,'refundsMinor':0,'netReceiptsMinor':700},
                            {'currency':'INR','receiptsMinor':1500,'refundsMinor':200,'netReceiptsMinor':1300}]
    assert not summarize_receipts(ledger,[advance],date(2026,11,2),date(2026,11,3),ZoneInfo('Asia/Kolkata'))['totals']


def test_current_occupancy_uses_in_service_rooms_and_explicit_checked_in_status():
    rooms=[{'roomNumber':'101'},{'roomNumber':'102'},{'roomNumber':'103','status':'maintenance'}]
    stay={'roomNumber':'101','checkIn':'2026-11-01','checkOut':'2026-11-04','status':'checked_in'}
    result=current_occupancy(rooms,[stay,{**stay,'roomNumber':'102','status':'confirmed'}],date(2026,11,3))
    assert result['available'] and result['occupiedRooms']==1 and result['inServiceRooms']==2 and result['percent']==50
    assert not current_occupancy(rooms,[stay,stay],date(2026,11,3))['available']
