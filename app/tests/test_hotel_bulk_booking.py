"""Bulk reservation contracts over isolated stores; never live Hotel records."""
from copy import deepcopy
from bson import ObjectId
import pytest
from app.tests.test_hotel_media_scope import setup


def fixture(client, slug):
    headers, db = setup(client, slug)
    kind, source = ObjectId(), ObjectId()
    db['room_types'].insert_one({'_id': kind, 'roomName': 'Bulk fixture',
        'basePrice': 500, 'maxOccupancy': 4, 'defaultOccupancy': 2,
        'extraPersonPrice': 200, 'currency': 'INR'})
    db['hotel_booking_sources'].insert_one({'_id': str(source), 'name': 'Direct', 'category': 'direct', 'active': True})
    for number in ('101', '102'):
        db['rooms'].insert_one({'_id': ObjectId(), 'roomNumber': number,
            'roomTypeId': str(kind), 'status': 'available', 'isActive': True})
    payload = {'request_key': 'bulk-fixture-request', 'revision': 0, 'reference': 'BULK-FIXTURE',
        'payer': {'name': 'Synthetic contact', 'phone': '0000000000'},
        'booking_source_id': str(source), 'expected_guests': 5,
        'allocations': [dict(key=key, room_type_id=str(kind), room_number=number,
            registration_pending=True, check_in='2026-12-01', check_out='2026-12-03',
            adults=guests, status='confirmed')
            for key, number, guests in [('a', '101', 3), ('b', '102', 2)]]}
    return headers, db, payload, str(kind)


@pytest.mark.parametrize('limit', [{'isBlocked': True}, {'heldRooms': 1}])
def test_bulk_quote_honours_closed_dates_and_reserved_capacity(client, limit):
    h, db, body, kind = fixture(client, 'bulk-limits')
    db['hotel_inventory_limits'].insert_one({'roomTypeId': kind, 'date': '2026-12-02', **limit})
    response = client.post('/hotel/reservation-groups/quote', headers=h, json=body)
    assert response.status_code == 409, response.text
    assert db['bookings'].count_documents({}) == 0


def test_bulk_quote_never_invents_rooms_and_rejects_duplicate_assignment(client):
    h, db, body, _ = fixture(client, 'bulk-rooms')
    duplicate = deepcopy(body)
    duplicate['allocations'][1]['room_number'] = '101'
    assert client.post('/hotel/reservation-groups/quote', headers=h, json=duplicate).status_code == 409
    for room in db['rooms'].find({}):
        db['rooms'].update_one({'_id': room['_id']}, {'$set': {'isActive': False}})
    response = client.post('/hotel/reservation-groups/quote', headers=h, json=body)
    assert response.status_code == 409, response.text


def test_bulk_save_rechecks_inventory_prices_and_retry_keeps_one_group(client, transactional_mongo):
    h, db, body, kind = fixture(client, 'bulk-save')
    path = '/hotel/reservation-groups'
    quote = client.post(path+'/quote', headers=h, json=body)
    assert quote.status_code == 200, quote.text
    assert quote.json()['total'] == 2400  # Two rooms x two nights + one extra guest.
    db['hotel_inventory_limits'].insert_one({'roomTypeId': kind, 'date': '2026-12-02', 'isBlocked': True})
    assert client.post(path, headers=h, json=body | {'quote_hash': quote.json()['hash']}).status_code == 409
    assert db['bookings'].count_documents({}) == 0
    db['hotel_inventory_limits'].delete_many({})
    db['room_types'].update_one({'_id': ObjectId(kind)}, {'$set': {'basePrice': 600}})
    assert client.post(path, headers=h, json=body | {'quote_hash': quote.json()['hash']}).status_code == 409
    quote = client.post(path+'/quote', headers=h, json=body).json()
    request = body | {'quote_hash': quote['hash']}
    saved = client.post(path, headers=h, json=request)
    assert saved.status_code == 201, saved.text
    group = saved.json()
    assert group['total'] == 2800 and len(group['bookingIds']) == 2
    assert client.post(path, headers=h, json=request).json()['id'] == group['id']
    assert db['bookings'].count_documents({}) == 2
    assert db['hotel_reservation_groups'].count_documents({}) == 1
    assert all(row['registrationPending'] for row in db['bookings'].find({}))
    edit = body | {'revision': group['revision'], 'reference': 'UPDATED-FIXTURE'}
    revised = client.post(path+'/quote', headers=h, params={'group_id': group['id']}, json=edit)
    assert revised.status_code == 200, revised.text
    revised = client.put(path+'/'+group['id'], headers=h, json=edit | {'quote_hash': revised.json()['hash']})
    assert revised.status_code == 200, revised.text
    assert revised.json()['bookingIds'] == group['bookingIds']
    assert revised.json()['revision'] == 2
    different = body | {'request_key': 'another-bulk-fixture'}
    assert client.post(path+'/quote', headers=h, json=different).status_code == 409


def test_bulk_failed_commit_leaves_no_partial_bookings(client, transactional_mongo, monkeypatch):
    h, db, body, _ = fixture(client, 'bulk-rollback')
    quote = client.post('/hotel/reservation-groups/quote', headers=h, json=body).json()
    collection = transactional_mongo[db.name]['hotel_reservation_groups']
    async def fail_save(*args, **kwargs):
        raise RuntimeError('Synthetic failure after child writes')
    monkeypatch.setattr(collection, 'replace_one', fail_save)
    result = client.post('/hotel/reservation-groups', headers=h, json=body | {'quote_hash': quote['hash']})
    assert result.status_code == 503, result.text
    assert db['bookings'].count_documents({}) == 0
    assert db['hotel_reservation_groups'].count_documents({}) == 0
