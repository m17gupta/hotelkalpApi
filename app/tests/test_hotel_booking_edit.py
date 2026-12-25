"""HTTP round trips over disposable fixtures: reviewed edits never create payments."""
from copy import deepcopy
from bson import ObjectId
import pytest
from app.tests.test_hotel_payment_policy import fixture, record


def setup_edit(client, slug):
    headers, db, bid, payment = fixture(client, slug)
    booking = db['bookings'].find_one({'_id':bid})
    db['bookings'].update_one({'_id':bid},{'$set':{'roomNumber':None,'status':'pending','totalMealCost':20,'grandTotal':120}})
    rid = ObjectId()
    db['rooms'].insert_one({'_id':rid,'roomNumber':'102','roomTypeId':booking['roomTypeId'],'isActive':True})
    db['pricing'].insert_one({'_id':ObjectId(),'room_id':str(rid),'base_price':150})
    return headers, db, bid, '/hotel/bookings/'+bid, str(rid), payment


def test_unassigned_stays_pending_and_requires_physical_room(client):
    h, db, bid, path, room, _ = setup_edit(client,'booking-edit-pending')
    for status in ['confirmed','checked_in','checked_out']:
        assert client.put('/hotel/bookings',headers=h,json={'id':bid,'status':status}).status_code == 422
    assert client.put('/hotel/bookings',headers=h,json={'id':bid,'room_number':'102'}).status_code == 409
    db['bookings'].update_one({'_id':bid},{'$set':{'status':'confirmed'}})
    read = client.get(path,headers=h).json()
    assert read['status']=='pending' and read['roomAssignmentPending']
    pending = client.get('/hotel/workspace/mobile/bookings?status=pending',headers=h).json()['items']
    assert any(row['id']==bid and row['status']=='pending' for row in pending)
    assert not client.get('/hotel/workspace/mobile/bookings?status=confirmed',headers=h).json()['items']
    assert client.put('/hotel/bookings',headers=h,json={'id':bid,'guest_phone':'111'}).status_code == 200
    assert db['bookings'].find_one({'_id':bid})['status']=='pending'
    assert client.post(path+'/edit-preview',headers=h,json={'room_id':'missing'}).status_code==422


def test_assign_review_save_reprices_preserves_meals_payments_and_readback(client, transactional_mongo):
    h, db, bid, path, rid, payment = setup_edit(client,'booking-edit-save')
    record(client,h,payment,5000,'edit-existing-deposit')
    before = deepcopy(db['bookings'].find_one({'_id':bid}))
    events = list(db['hotel_booking_advances'].find())
    payload = {'room_id':rid,'check_in':'2026-11-03','check_out':'2026-11-05','guest_name':'Updated Guest','special_requests':'Late arrival'}
    preview = client.post(path+'/edit-preview',headers=h,json=payload)
    assert preview.status_code==200,preview.text
    q=preview.json()
    assert (q['roomNumber'],q['status'],q['nights'],q['roomTotal'],q['mealTotal'],q['total'])==('102','confirmed',2,300,20,320)
    assert q['quote']['source']=='room_rate'
    assert db['bookings'].find_one({'_id':bid})==before
    result=client.put(path+'/edit',headers=h,json=payload|{'expected_source_hash':q['sourceHash']})
    assert result.status_code==200,result.text
    saved=client.get(path,headers=h).json()
    assert saved['roomNumber']=='102' and saved['grandTotal']==320 and saved['guestName']=='Updated Guest'
    assert db['bookings'].find_one({'_id':bid})['totalMealCost']==20
    assert list(db['hotel_booking_advances'].find())==events
    assert db['hotel_invoices'].count_documents({})==0
    summary=client.get(payment+'/payment-summary',headers=h).json()
    assert summary['balanceMinor']==27000 and summary['receivedMinor']==5000
    assert client.put(path+'/edit',headers=h,json=payload|{'expected_source_hash':q['sourceHash']}).status_code==409


def test_rate_and_booking_change_invalidate_review_and_no_double_allocation(client):
    h, db, bid, path, rid, _ = setup_edit(client,'booking-edit-conflict')
    payload={'room_id':rid}
    q=client.post(path+'/edit-preview',headers=h,json=payload).json()
    db['pricing'].update_one({'room_id':rid},{'$set':{'base_price':175}})
    assert client.put(path+'/edit',headers=h,json=payload|{'expected_source_hash':q['sourceHash']}).status_code==409
    q=client.post(path+'/edit-preview',headers=h,json=payload).json()
    other=deepcopy(db['bookings'].find_one({'_id':bid}));other['_id']='occupied';other.update(roomNumber='102',status='confirmed')
    db['bookings'].insert_one(other)
    assert client.put(path+'/edit',headers=h,json=payload|{'expected_source_hash':q['sourceHash']}).status_code==409
    assert db['bookings'].find_one({'_id':bid})['roomNumber'] is None


def test_issued_group_currency_and_permissions_fail_closed(client):
    h, db, bid, path, rid, _ = setup_edit(client,'booking-edit-guards')
    assert client.post(path+'/edit-preview',json={'room_id':rid}).status_code in (401,403)
    assert client.put(path+'/edit',headers=h,json={'room_id':rid}).status_code==409
    assert client.post(path+'/edit-preview',headers=h,json={'grand_total':1}).status_code==422
    db['hotel_invoices'].insert_one({'_id':'issued-other','status':'issued','bookingIds':[bid]})
    assert client.post(path+'/edit-preview',headers=h,json={'room_id':rid}).status_code==409
    db['hotel_invoices'].delete_many({})
    db['bookings'].update_one({'_id':bid},{'$set':{'groupId':'group'}})
    assert client.get(path+'/edit-options',headers=h).status_code==409
    db['bookings'].update_one({'_id':bid},{'$unset':{'groupId':''},'$set':{'currency':'USD'}})
    assert client.post(path+'/edit-preview',headers=h,json={'room_id':rid}).status_code==409


def test_source_only_keeps_charges_and_unassigned_pending(client):
    h, db, bid, path, rid, _ = setup_edit(client,'booking-edit-source')
    source=client.post('/hotel/booking-sources',headers=h,json={'name':'Reception','is_active':True}).json()
    payload={'booking_source_id':source['id'],'booking_source_detail':'EXT-123','guest_name':'Edited name'}
    q=client.post(path+'/edit-preview',headers=h,json=payload)
    assert q.status_code==200,q.text
    assert q.json()['total']==120 and q.json()['status']=='pending' and q.json()['quote'] is None
    save=client.put(path+'/edit',headers=h,json=payload|{'expected_source_hash':q.json()['sourceHash']})
    assert save.status_code==200,save.text
    assert save.json()['bookingSourceId']==source['id']


def test_room_type_only_create_is_pending_and_foreign_room_cannot_be_assigned(client):
    h, db, bid, path, rid, _ = setup_edit(client,'booking-edit-isolation')
    h2, db2, bid2, path2, rid2, _ = setup_edit(client,'booking-edit-other')
    assert client.get(path+'/edit-options',headers=h2).status_code==404
    assert client.post(path+'/edit-preview',headers=h,json={'room_id':rid2}).status_code==422
    base=db['bookings'].find_one({'_id':bid})
    result=client.post('/hotel/bookings',headers=h|{'Idempotency-Key':'unassigned-create-check'},json={'guest_name':'Unassigned guest','guest_email':'fixture@example.invalid',
        'guest_phone':'000','room_type_id':base['roomTypeId'],'room_type_name':'Fixture room','check_in':'2026-12-01',
        'check_out':'2026-12-02','nights':1,'adults':1,'status':'confirmed'})
    assert result.status_code==201,result.text
    assert result.json()['status']=='pending'
    assert db['bookings'].find_one({'_id':result.json()['id']})['status']=='pending'


def test_legacy_missing_timestamps_do_not_invalidate_the_review(client):
    h, db, bid, path, rid, _ = setup_edit(client,'booking-edit-legacy')
    db['bookings'].update_one({'_id':bid},{'$unset':{'createdAt':'','updatedAt':''}})
    payload={'room_id':rid}
    review=client.post(path+'/edit-preview',headers=h,json=payload)
    assert review.status_code==200,review.text
    result=client.put(path+'/edit',headers=h,json=payload|{'expected_source_hash':review.json()['sourceHash']})
    assert result.status_code==200,result.text


def test_meal_package_follows_revised_nights_and_guests(client):
    h, db, bid, path, rid, _ = setup_edit(client,'booking-edit-meals')
    mid=ObjectId()
    db['meal_plans'].insert_one({'_id':mid,'name':'Breakfast','pricePerPersonPerNight':25})
    db['bookings'].update_one({'_id':bid},{'$set':{'mealPlanId':str(mid),'totalMealCost':25,'grandTotal':125}})
    payload={'room_id':rid,'check_in':'2026-11-03','check_out':'2026-11-05','adults':2}
    q=client.post(path+'/edit-preview',headers=h,json=payload)
    assert q.status_code==200,q.text
    assert q.json()['mealTotal']==100 and q.json()['total']==400
    result=client.put(path+'/edit',headers=h,json=payload|{'expected_source_hash':q.json()['sourceHash']})
    assert result.status_code==200,result.text
    assert result.json()['totalMealCost']==100 and result.json()['grandTotal']==400


@pytest.mark.parametrize(('nights', 'total'), [(1, 840), (4, 3360)])
def test_booking_rate_flows_to_standard_company_invoice_and_balance(client, transactional_mongo, nights, total):
    h, db, bid, path, rid, payment = setup_edit(client, 'negotiated-rate-' + str(nights))
    db['bookings'].update_one({'_id': bid}, {'$set': {'totalMealCost': 0, 'grandTotal': 100}})
    db['document_settings'].update_one({'_id': 'billing'}, {'$set': {
        'gstin': 'SYNTHETIC-ISSUER', 'taxes.hotel.enabled': True,
        'taxes.hotel.cgst_rate': 2.5, 'taxes.hotel.sgst_rate': 2.5}})
    company = {'_id': 'mobile-company-rate', 'recordType': 'organization', 'name': 'Synthetic Company',
               'addressLine1': 'Fixture Office', 'city': 'Fixture City', 'country': 'IN',
               'taxId': 'SYNTHETIC-BUYER', 'active': True, 'revision': 1}
    db['business_crm_contacts'].insert_one(company)
    record(client, h, payment, 5000, 'unchanged-rate-deposit')
    receipts = deepcopy(list(db['hotel_booking_advances'].find()))
    rates = deepcopy(list(db['pricing'].find()))
    types = deepcopy(list(db['room_types'].find()))
    payload = {'nightly_rate_override': '800.00', 'rate_override_reason': 'Agreed historical room price',
               'room_id': rid, 'check_in': '2026-11-01', 'check_out': f'2026-11-{nights+1:02d}'}
    preview = client.post(path + '/edit-preview', headers=h, json=payload)
    assert preview.status_code == 200, preview.text
    q = preview.json()
    assert q['roomTotal'] == 800*nights and q['quote']['source'] == 'booking_override'
    saved = client.put(path + '/edit', headers=h, json=payload | {'expected_source_hash': q['sourceHash']})
    assert saved.status_code == 200, saved.text
    assert list(db['pricing'].find()) == rates and list(db['room_types'].find()) == types
    assert list(db['hotel_booking_advances'].find()) == receipts
    quote = db['bookings'].find_one({'_id': bid})['baseQuote']
    assert quote['rateOverride']['nightlyRate'] == 800
    assert quote['rateOverrideHistory'][-1]['actorId']
    # A later normal stay edit keeps the negotiated rate, even if the room rate changes.
    db['pricing'].update_one({'room_id': rid}, {'$set': {'base_price': 1900}})
    later = client.post(path + '/edit-preview', headers=h, json={'check_out': f'2026-11-{nights+2:02d}'})
    assert later.status_code == 200, later.text
    assert later.json()['roomTotal'] == 800*(nights+1)
    selection = {'bookingIds': [bid], 'documentType': 'tax_invoice', 'taxEnabled': True,
                 'recipientKind': 'company', 'companyId': company['_id'], 'requestKey': 'rate-invoice-fixture'}
    draft = client.post('/hotel/invoices/selection', headers=h, json=selection)
    assert draft.status_code == 200, draft.text
    invoice = draft.json()['data']['invoice']
    assert invoice['totals']['total_payable'] == total
    assert invoice['client']['name'] == company['name']
    assert invoice['client']['gstin'] == company['taxId']
    assert invoice['stay']['guest_name'] == 'Synthetic Guest'
    summary = client.get(payment + '/payment-summary', headers=h).json()
    assert (summary['chargeMinor'], summary['receivedMinor'], summary['balanceMinor']) == (total*100, 5000, total*100-5000)
    assert list(db['hotel_booking_advances'].find()) == receipts
    assert db['hotel_invoices'].count_documents({'status': 'issued'}) == 0


@pytest.mark.parametrize('rate', [-1, 0, 'NaN', 'Infinity', '800.001', 100000000])
def test_invalid_override_rejected(client, rate):
    h, db, bid, path, rid, _ = setup_edit(client, 'invalid-rate')
    before = deepcopy(db['bookings'].find_one({'_id': bid}))
    result = client.post(path + '/edit-preview', headers=h, json={'nightly_rate_override': rate, 'rate_override_reason': 'Agreed rate'})
    assert result.status_code == 422
    assert db['bookings'].find_one({'_id': bid}) == before


def test_rate_override_guards_clear_and_stale_review(client):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.api.routes.kalp_hotel.bookings import rate_edit_authority
    from app.schemas.kalp_hotel.booking_edit import BookingEdit
    h, db, bid, path, rid, _ = setup_edit(client, 'rate-review-guards')
    payload = {'nightly_rate_override': 800, 'rate_override_reason': 'Agreed rate'}
    with pytest.raises(HTTPException) as denied:
        rate_edit_authority(BookingEdit(**payload), SimpleNamespace(permissions=['hotel.reservations.manage']))
    assert denied.value.status_code == 403
    assert client.post(path + '/edit-preview', headers=h, json={'nightly_rate_override': 800}).status_code == 422
    assert client.post(path + '/edit-preview', headers=h, json=payload | {'clear_rate_override': True}).status_code == 422
    q = client.post(path + '/edit-preview', headers=h, json=payload).json()
    stale = client.put(path + '/edit', headers=h, json=payload | {'nightly_rate_override': 900, 'expected_source_hash': q['sourceHash']})
    assert stale.status_code == 409
    assert client.put(path + '/edit', headers=h, json=payload | {'expected_source_hash': q['sourceHash']}).status_code == 200
    repeat = client.post(path + '/edit-preview', headers=h, json=payload).json()
    assert client.put(path + '/edit', headers=h, json=payload | {'expected_source_hash': repeat['sourceHash']}).status_code == 200
    clearing = {'clear_rate_override': True, 'rate_override_reason': 'Restore configured room price'}
    q = client.post(path + '/edit-preview', headers=h, json=clearing).json()
    result = client.put(path + '/edit', headers=h, json=clearing | {'expected_source_hash': q['sourceHash']})
    assert result.status_code == 200, result.text
    quote = db['bookings'].find_one({'_id': bid})['baseQuote']
    assert not quote.get('rateOverride') and len(quote['rateOverrideHistory']) == 3
    db['hotel_invoices'].insert_one({'_id': 'issued-rate', 'status': 'issued', 'bookingIds': [bid]})
    assert client.post(path + '/edit-preview', headers=h, json=payload).status_code == 409
