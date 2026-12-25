"""Single-document receipts remain usable; multi-document issuance stays gated."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from app.tests.test_hotel_payment_policy import fixture, record
from app.tests.test_hotel_transaction_support import Database, STANDALONE, PAYLOAD
from app.services.kalp_hotel import booking_advances as booking, receipt_collection


def test_standalone_partial_agent_cash_upi_receipts_and_replay_do_not_issue(client, mock_mongo, monkeypatch):
    async def command(*args, **kwargs): return STANDALONE
    monkeypatch.setattr(mock_mongo, 'admin', SimpleNamespace(command=command), raising=False)
    h, db, bid, path = fixture(client, 'standalone-booking-receipts')
    first = client.get(path+'/payments', headers=h).json()
    assert first['canRecord'] and not first['canIssue']
    assert not first['transactionSupport']['supported']
    agent, agent_payload = record(client, h, path, 3000, 'standalone-agent', collector='agent', collectorName='Fixture OTA', method='bank_transfer')
    assert agent['balanceMinor'] == 7000 and agent['agentCollectedMinor'] == 3000
    assert client.post(path+'/payments', headers=h, json=agent_payload).json()['receivedMinor'] == 3000
    assert client.post(path+'/payments', headers=h, json=agent_payload|{'amountMinor':4000}).status_code == 409
    cash, _ = record(client, h, path, 2000, 'standalone-cash', method='cash')
    assert cash['receivedMinor'] == 5000 and cash['balanceMinor'] == 5000
    paid, payload = record(client, h, path, 5000, 'standalone-upi-qr', method='upi')
    assert paid['receivedMinor'] == 10000 and paid['balanceMinor'] == 0
    assert paid['hotelReceivedMinor'] == 7000 and paid['agentCollectedMinor'] == 3000
    assert paid['agentSettlementStatus'] == 'not_recorded'
    assert not paid['canRecord'] and not paid['canIssue']
    assert client.get(path+'/payment-summary', headers=h).json()['status'] == 'paid'
    assert client.post(path+'/issue-invoice', headers=h, json={'sourceHash':paid['sourceHash']}).status_code == 503
    assert len(db['hotel_booking_advances'].find_one({'_id':bid})['events']) == 3
    for collection in ('hotel_invoices','hotel_finance_events','hotel_invoice_claims','hotel_invoice_numbers','hotel_invoice_counters'):
        assert db[collection].count_documents({}) == 0
    assert client.post(path+'/payments', headers=h, json=payload|{'requestKey':'stale-extra','reference':'stale-extra'}).status_code == 409


def test_competing_receipts_cannot_both_commit_the_same_revision():
    async def scenario():
        db = Database()
        ready = asyncio.Event()
        arrivals = 0
        @asynccontextmanager
        async def expired_lock(*args, **kwargs): yield
        async def validate(*args):
            nonlocal arrivals
            arrivals += 1
            if arrivals == 2: ready.set()
            await ready.wait()
        async def read(*args):
            doc = await db['hotel_booking_advances'].find_one({'_id':'fixture'}) or {}
            events = doc.get('events', [])
            return {'events':events, 'revision':doc.get('revision',0), 'sourceHash':'hash', 'currency':'INR',
                    'balanceMinor':1000-sum(row['amountMinor'] for row in events), 'invoiceIssued':False}
        with patch.object(booking,'database',return_value=db), patch.object(booking,'inventory_lock',expired_lock), \
             patch.object(booking,'read',read), patch.object(booking,'booking',AsyncMock(return_value=SimpleNamespace(status='confirmed'))), \
             patch.object(receipt_collection,'validate',validate):
            results = await asyncio.gather(
                booking.record(db.name,'fixture',PAYLOAD,'actor'),
                booking.record(db.name,'fixture',PAYLOAD|{'requestKey':'second-key','reference':'second-reference'},'actor'),
                return_exceptions=True)
        assert sum(isinstance(value,dict) for value in results) == 1
        errors = [value for value in results if isinstance(value,HTTPException)]
        assert len(errors) == 1 and errors[0].status_code == 409
        saved = await db['hotel_booking_advances'].find_one({'_id':'fixture'})
        assert saved['revision'] == 1 and len(saved['events']) == 1
    asyncio.run(scenario())


def test_optional_reference_allows_multiple_receipts_but_request_key_remains_idempotent(client):
    h,db,bid,path=fixture(client,'optional-reference')
    first,payload=record(client,h,path,2000,'empty-reference-one',reference='')
    assert first['receivedMinor']==2000
    assert client.post(path+'/payments',headers=h,json=payload).json()['receivedMinor']==2000
    second,_=record(client,h,path,2000,'empty-reference-two',reference='')
    assert second['receivedMinor']==4000
    state=client.get(path+'/payments',headers=h).json()
    omitted={k:v for k,v in payload.items() if k!='reference'}|{'requestKey':'omitted-reference','expectedRevision':state['revision'],'sourceHash':state['sourceHash']}
    assert client.post(path+'/payments',headers=h,json=omitted).json()['receivedMinor']==6000
    assert len(db['hotel_booking_advances'].find_one({'_id':bid})['events'])==3
