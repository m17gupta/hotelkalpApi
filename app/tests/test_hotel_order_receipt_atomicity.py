import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from app.tests.test_hotel_payment_policy import fixture, record
from app.tests.test_hotel_transaction_support import Database, STANDALONE, PAYLOAD
from app.services.kalp_hotel import source_advances as source, receipt_collection


def test_standalone_kitchen_payments_and_summary_keep_room_and_order_balances_separate(client,mock_mongo,monkeypatch):
    async def command(*args,**kwargs):return STANDALONE
    monkeypatch.setattr(mock_mongo,'admin',SimpleNamespace(command=command),raising=False)
    h,db,bid,booking_path=fixture(client,'order-atomic')
    db['document_settings'].update_one({'_id':'billing'},{'$set':{'taxes.food.enabled':False}})
    db['hotel_service_orders'].insert_one({'_id':'order-one','bookingId':bid,'reference':'SO-1','status':'open','guest':'Synthetic Guest','room':'101','currency':'INR','lines':[{'itemId':'tea','kind':'kitchen','name':'Tea','unit':'cup','quantity':2,'rateMinor':5000,'amountMinor':10000}]})
    path='/hotel/workspace/mobile/billing/kitchen/order-one'
    state=client.get(path+'/payments',headers=h)
    assert state.status_code==200
    assert state.json()['canRecord'] and not state.json()['canIssue']
    first,payload=record(client,h,path,4000,'order-cash-fixture',reference='')
    assert first['balanceMinor']==6000
    assert client.post(path+'/payments',headers=h,json=payload).json()['receivedMinor']==4000
    second,_=record(client,h,path,6000,'order-upi-fixture',method='upi',reference='')
    assert second['balanceMinor']==0 and not second['canIssue']
    summary=client.get(booking_path+'/payment-summary',headers=h).json()
    assert summary['balanceMinor']==10000
    assert {c['kind']:c['balanceMinor'] for c in summary['charges']}=={'booking':10000,'kitchen':0}
    assert client.post(path+'/issue-invoice',headers=h,json={'sourceHash':second['sourceHash']}).status_code==503
    assert db['hotel_invoice_claims'].count_documents({})==0 and db['hotel_invoices'].count_documents({})==0


def test_competing_order_receipts_cannot_both_commit_same_revision():
    async def scenario():
        db=Database();ready=asyncio.Event();arrivals=0
        @asynccontextmanager
        async def expired_lock(*args,**kwargs):yield
        async def validate(*args):
            nonlocal arrivals
            arrivals+=1
            if arrivals==2:ready.set()
            await ready.wait()
        async def read(*args):
            doc=await db['hotel_source_advances'].find_one({'_id':'order-kitchen-one'}) or {}
            events=doc.get('events',[])
            return {'events':events,'revision':doc.get('revision',0),'sourceHash':'hash','currency':'INR','balanceMinor':1000-sum(e['amountMinor'] for e in events),'invoiceIssued':False,'invoiceReady':True,'transactionSupport':{'supported':False}}
        with patch.object(source,'database',return_value=db),patch.object(source,'inventory_lock',expired_lock),patch.object(source,'read',read),patch.object(source,'snapshot',AsyncMock(return_value={'bookingIds':[],'relatedBookingId':'booking'})),patch.object(receipt_collection,'validate',validate):
            results=await asyncio.gather(source.record(db.name,'kitchen','one',PAYLOAD,'actor'),source.record(db.name,'kitchen','one',PAYLOAD|{'requestKey':'other-key','reference':''},'actor'),return_exceptions=True)
        assert sum(isinstance(r,dict) for r in results)==1
        assert sum(isinstance(r,HTTPException) and r.status_code==409 for r in results)==1
        doc=await db['hotel_source_advances'].find_one({'_id':'order-kitchen-one'})
        assert doc['revision']==1 and len(doc['events'])==1
    asyncio.run(scenario())
