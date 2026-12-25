import asyncio
from datetime import UTC, datetime, timedelta
from bson import ObjectId
import pytest
from fastapi import HTTPException
from app.tests.test_hotel_payment_policy import fixture
from app.services.kalp_hotel import notifications as service

PATH='/hotel/workspace/mobile/notifications'


def test_notification_kind_and_unread_filters_apply_before_pagination():
    from unittest.mock import AsyncMock, patch
    mongo = pytest.importorskip('mongomock_motor').AsyncMongoMockClient()
    db = mongo['notification_filter_fixture']
    items = [{'id':str(i),'kind':'payment' if i in {21,25,29} else 'booking'} for i in range(35)]
    async def scenario():
        await db['hotel_notification_reads'].insert_one({'actor':'owner','eventKey':'25'})
        with patch.object(service,'database',return_value=db), patch.object(service,'candidates',AsyncMock(return_value=items)), patch.object(service,'enrich',AsyncMock()):
            first = await service.feed('fixture','owner',['hotel.reservations.read'],limit=2,kind='payment')
            second = await service.feed('fixture','owner',['hotel.reservations.read'],offset=2,limit=2,kind='payment')
            unread = await service.feed('fixture','owner',['hotel.reservations.read'],limit=2,kind='payment',unread_only=True)
            assert [row['id'] for row in first['items']] == ['21','25']
            assert first['total'] == second['total'] == 3 and first['nextOffset'] == 2
            assert [row['id'] for row in second['items']] == ['29'] and second['nextOffset'] is None
            assert [row['id'] for row in unread['items']] == ['21','29'] and unread['total'] == 2
            assert unread['unreadCount'] == 34
    asyncio.run(scenario())


def test_inbox_reads_real_records_suppresses_samples_and_persists_read_state(client):
    headers,db,bid,_=fixture(client,'inbox-live')
    now=datetime.now(UTC)
    db['hotel_guests'].insert_one({'_id':ObjectId(),'firstName':'Fixture guest','phone':'PRIVATE-PHONE','aadharNo':'PRIVATE-ID','createdAt':now})
    db['bookings'].insert_one({'_id':'hidden-sample','guestName':'HIDDEN SAMPLE','isTest':True,'updatedAt':now})
    db['hotel_service_orders'].insert_one({'_id':'tea-order','bookingId':bid,'guest':'Synthetic Guest','room':'101','reference':'SO-TEA',
        'currency':'INR','status':'open','subtotalMinor':12000,'createdAt':now,'updatedAt':now,
        'lines':[{'kind':'kitchen','name':'Tea','quantity':2,'rateMinor':1000,'amountMinor':2000,'unit':'cup'},
                 {'kind':'kitchen','name':'Sandwich','quantity':1,'rateMinor':10000,'amountMinor':10000,'unit':'plate'}]})
    before=db['hotel_notification_reads'].count_documents({})
    response=client.get(PATH,headers=headers)
    assert response.status_code==200,response.text
    value=response.json()
    assert value['unreadCount']==len(value['items']) and len(value['items'])==3
    assert db['hotel_notification_reads'].count_documents({})==before
    assert all(secret not in response.text for secret in ['HIDDEN SAMPLE','PRIVATE-PHONE','PRIVATE-ID','requestFingerprint'])
    order=next(row for row in value['items'] if row['kind']=='order')
    assert order['title']=='Tea × 2 · Sandwich × 1' and order['room']=='101'
    assert order['amountMinor']==12000 and order['paymentStatus']=='unpaid'
    assert client.get('/hotel/workspace/mobile/orders/tea-order',headers=headers).status_code==200
    result=client.post(PATH+'/read',headers=headers,json={'ids':[order['id']]})
    assert result.status_code==200,result.text
    again=client.get(PATH,headers=headers).json()
    assert next(row for row in again['items'] if row['id']==order['id'])['read']
    assert again['unreadCount']==value['unreadCount']-1
    db['hotel_service_orders'].update_one({'_id':'tea-order'},{'$set':{'status':'done','updatedAt':now+timedelta(seconds=1)}})
    changed=client.get(PATH,headers=headers).json()
    assert not next(row for row in changed['items'] if row['kind']=='order')['read']
    assert client.post(PATH+'/read',headers=headers,json={'ids':[order['id']]}).status_code==409


def test_receipts_are_distinct_and_invoice_allocation_does_not_duplicate_them(client):
    h,db,bid,_=fixture(client,'inbox-payments')
    now=datetime.now(UTC)
    event={'id':'receipt-one','amountMinor':4000,'currency':'INR','createdAt':now,'requestKey':'private-key','note':'PRIVATE-NOTE'}
    db['hotel_booking_advances'].insert_one({'_id':bid,'bookingId':bid,'events':[event],'revision':1,'updatedAt':now})
    db['hotel_finance_events'].insert_one({'_id':'advance-receipt-one','bookingAdvanceId':'receipt-one','invoiceId':bid,'kind':'receipt','amountMinor':4000,'createdAt':now})
    value=client.get(PATH,headers=h)
    assert value.status_code==200,value.text
    payments=[row for row in value.json()['items'] if row['kind']=='payment']
    assert len(payments)==1 and payments[0]['amountMinor']==4000
    assert payments[0]['paymentStatus']=='partially_paid' and payments[0]['name']=='Synthetic Guest'
    assert 'private-key' not in value.text and 'PRIVATE-NOTE' not in value.text
    assert client.get(PATH,headers=h,params={'offset':0,'limit':1}).json()['nextOffset']==1
    assert client.get(PATH).status_code in {401,403}


def test_inbox_role_user_tenant_scope_and_inert_historical_property(client,monkeypatch):
    h,db,bid,_=fixture(client,'inbox-scope')
    other,other_db,_,_=fixture(client,'inbox-other')
    item=client.get(PATH,headers=h).json()['items'][0]
    assert client.post(PATH+'/read',headers=other,json={'ids':[item['id']]}).status_code==409
    assert client.get(PATH,headers=h|{'x-tenant-db':'foreign'}).status_code==403
    name=db.name
    rows=asyncio.run(service.feed(name,'limited',['hotel.reservations.read']))['items']
    assert rows and all('amountMinor' not in row and 'paymentStatus' not in row for row in rows)
    asyncio.run(service.mark_read(name,'one',['hotel.reservations.read'],[rows[0]['id']]))
    assert asyncio.run(service.feed(name,'one',['hotel.reservations.read']))['items'][0]['read']
    assert not asyncio.run(service.feed(name,'two',['hotel.reservations.read']))['items'][0]['read']
    with pytest.raises(HTTPException):asyncio.run(service.feed(name,'none',[]))
    from app.db import hotel_scope,mongo
    monkeypatch.setattr(hotel_scope,'raw_database',mongo.get_runtime_motor_database)
    db['bookings'].update_one({'_id':bid},{'$set':{'_property_id':'A'}})
    token=hotel_scope.property_scope.set({'database':name,'id':'B','legacy':False})
    try:
        assert asyncio.run(service.feed(name,'limited',['hotel.reservations.read']))['items']
        asyncio.run(service.mark_read(name,'limited',['hotel.reservations.read'],[rows[0]['id']]))
    finally: hotel_scope.property_scope.reset(token)


def test_legacy_dates_and_guest_duplicates_keep_stable_read_identity(client):
    h,db,bid,_=fixture(client,'inbox-legacy')
    legacy = db['bookings'].find_one({'_id':bid})
    legacy.pop('createdAt', None)
    legacy.pop('updatedAt', None)
    legacy.update(created_at='2026-01-01T12:00:00Z', updated_at='2026-11-03T10:30:00Z')
    db['bookings'].replace_one({'_id':bid},legacy)
    guest=ObjectId()
    db['hotel_guests'].insert_one({'_id':guest,'firstName':'Canonical','createdAt':datetime.now(UTC)})
    db['customers'].insert_one({'_id':guest,'firstName':'Legacy','createdAt':datetime.now(UTC)})
    first=client.get(PATH,headers=h).json()['items']
    second=client.get(PATH,headers=h).json()['items']
    assert [row['id'] for row in first]==[row['id'] for row in second]
    assert sum(row['kind']=='registration' for row in first)==1
    assert next(row for row in first if row['kind']=='booking')['at']=='2026-11-03T10:30:00+00:00'
