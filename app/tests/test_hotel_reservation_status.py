"""Booking-backed room labels over isolated receipts; no live funds or guests."""
import asyncio
from datetime import date
from bson import ObjectId
from app.services.kalp_hotel import reservation_status as service
from app.tests.test_hotel_bulk_booking import fixture


def read(db, records):
    return asyncio.run(service.room_rows(db.name, records, date(2026, 12, 1)))


def seed(db, kind, number='101', **extra):
    row = {'_id': str(ObjectId()), 'roomTypeId': kind, 'roomNumber': number,
           'status': 'confirmed', 'checkIn': '2026-12-01', 'checkOut': '2026-12-03',
           'currency': 'INR', **extra}
    db['bookings'].insert_one(row)
    return row


def receipt(db, bid, amount=1000, **extra):
    db['hotel_booking_advances'].insert_one({'_id': bid, 'events': [
        {'amountMinor': amount, 'currency': 'INR', 'method': 'cash', **extra}]})


def test_unpaid_booking_blocks_then_advance_books_only_assigned_room(client):
    h, db, body, kind = fixture(client, 'status-advance')
    rooms = list(db['rooms'].find({}))
    assert [r['reservationStatus'] for r in read(db, rooms)] == ['available', 'available']
    booking = seed(db, kind)
    assert [r['reservationStatus'] for r in read(db, rooms)] == ['blocked', 'available']
    receipt(db, booking['_id'])
    assert [r['reservationStatus'] for r in read(db, rooms)] == ['booked', 'available']
    # The original reservation remains the one inventory hold; status reads do
    # not create another block, invoice, payment or booking.
    assert db['bookings'].count_documents({}) == 1
    assert db['hotel_invoices'].count_documents({}) == 0
    assert db['hotel_finance_events'].count_documents({}) == 0
    assert client.post('/hotel/reservation-groups/quote',headers=h,json=body).status_code == 409
    db['bookings'].update_one({'_id':booking['_id']},{'$set':{'roomNumber':None}})
    assert all(r['reservationStatus']=='available' for r in read(db, rooms))
    assert client.get('/hotel/bookings/'+booking['_id'],headers=h).json()['reservationStatus']=='booked'


def test_group_advance_does_not_depend_on_individual_invoice_or_assignment(client):
    _, db, _, kind = fixture(client, 'status-group')
    seed(db, kind, groupId='group-fixture')
    seed(db, kind, number=None, groupId='group-fixture')
    db['hotel_source_advances'].insert_one({'_id':'group-group-fixture','events':[{'amountMinor':200,'currency':'INR','method':'upi'}]})
    assert [r['reservationStatus'] for r in read(db,list(db['rooms'].find({})))]==['booked','available']


def test_simulation_refund_cancelled_and_out_of_order_are_not_booked(client):
    _, db, _, kind = fixture(client, 'status-refund')
    row = seed(db, kind)
    rooms = list(db['rooms'].find({}))
    receipt(db,row['_id'],mode='simulation',method='simulation')
    assert read(db,rooms)[0]['reservationStatus']=='blocked'
    iid=row['_id']
    db['hotel_invoices'].insert_one({'_id':iid,'status':'issued','number':'FIXTURE',
        'sourceHash':'fixture','data':{'currency':{'code':'INR'},'invoice':{'totals':{'total_payable':100}}}})
    for kind_ in ['receipt','refund']:
        db['hotel_finance_events'].insert_one({'invoiceId':iid,'kind':kind_,'amountMinor':1000,'currency':'INR','mode':'recorded'})
    assert read(db,rooms)[0]['reservationStatus']=='blocked'
    db['hotel_finance_events'].delete_many({'kind':'refund'})
    assert read(db,rooms)[0]['reservationStatus']=='booked'
    rooms[0]['status']='out_of_order'
    assert read(db,rooms)[0]['reservationStatus']=='out_of_order'
    rooms[0]['status']='available'
    db['bookings'].update_one({'_id':iid},{'$set':{'status':'cancelled'}})
    assert read(db,rooms)[0]['reservationStatus']=='available'


def test_room_status_is_date_scoped_and_never_returns_contacts_or_amounts(client):
    h, db, _, kind = fixture(client, 'status-dates')
    row=seed(db,kind,guestName='Private fixture',guestPhone='0000000000')
    receipt(db,row['_id'])
    rooms=list(db['rooms'].find({}))
    assert read(db,rooms)[0]['reservationStatus']=='booked'
    result=asyncio.run(service.room_rows(db.name,rooms,date(2026,12,3)))
    assert all(r['reservationStatus']=='available' for r in result)
    assert all(not set(r)&{'guestName','guestPhone','amountMinor','events'} for r in result)
    assert client.get('/hotel/workspace/mobile/inventory/rooms',headers=h).status_code==200
    bootstrap=client.get('/hotel/workspace/bootstrap/rooms',headers=h)
    assert bootstrap.status_code==200,bootstrap.text
    assert all('reservationStatus' in r for r in bootstrap.json()['items'])


def test_payment_and_room_status_use_business_history(client,monkeypatch):
    from app.db import mongo, hotel_scope
    from app.db.hotel_scope import property_scope
    _, db, _, kind=fixture(client,'status-properties')
    monkeypatch.setattr(hotel_scope,'raw_database',mongo.get_runtime_motor_database)
    monkeypatch.setattr(service,'get_runtime_motor_database',hotel_scope.get_hotel_database)
    a=seed(db,kind,_property_id='a')
    receipt(db,a['_id'])
    room={'id':'fixture-room','roomTypeId':kind,'roomNumber':'101','status':'available'}
    token=property_scope.set({'database':db.name,'id':'b','legacy':False})
    try:
        assert read(db,[room])[0]['reservationStatus']!='available'
    finally:property_scope.reset(token)
