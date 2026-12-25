"""Selectable room types, using isolated tenant/property stores only."""
import asyncio
from copy import deepcopy
from bson import ObjectId
from app.tests.test_hotel_bulk_booking import fixture
from app.tests.test_hotel_reservation_status import seed
from app.services.kalp_hotel import room_type_options as options

PATH = '/hotel/hotel-settings/room-types'


def save(client, headers, selected):
    state = client.get(PATH, headers=headers)
    assert state.status_code == 200, state.text
    return client.put(PATH, headers=headers, json={'selected': selected, 'revision': state.json()['revision']})


def test_catalogue_aliases_empty_selection_and_non_destructive_restore(client):
    h, db, body, kind = fixture(client, 'type-options-toggle')
    db['room_types'].update_one({'_id': ObjectId(kind)}, {'$set': {'roomName': 'Deluxe Room'}})
    row = seed(db, kind)
    before = {c: list(db[c].find({})) for c in ('rooms', 'room_types', 'bookings')}
    state = client.get(PATH, headers=h).json()
    assert state['selected'] == ['deluxe']
    assert len([x for x in state['items'] if x['value'] == 'deluxe']) == 1
    assert state['activeRoomTypeIds'] == [kind]
    assert save(client, h, []).status_code == 200
    assert client.get(PATH, headers=h).json()['activeRoomTypeIds'] == []
    assert client.post('/hotel/reservation-groups/quote', headers=h, json=body).status_code == 409
    assert client.get('/hotel/bookings/'+row['_id'], headers=h).status_code == 200
    for c, records in before.items(): assert list(db[c].find({})) == records
    assert save(client, h, ['deluxe', 'super-deluxe']).status_code == 200
    assert client.get(PATH, headers=h).json()['activeRoomTypeIds'] == [kind]
    assert db['room_types'].count_documents({}) == 1  # Checkbox does not invent prices or inventory.
    assert options.key_for('super-deluxe room') == 'super-deluxe'


def test_new_types_and_rooms_enforced_existing_type_edits_preserved(client):
    h, db, _, kind = fixture(client, 'type-options-writes')
    assert save(client, h, ['super-deluxe']).status_code == 200
    response = client.post('/hotel/room-types', headers=h, json={'roomName': 'Super Deluxe', 'basePrice': 500, 'maxOccupancy': 2})
    assert response.status_code == 201, response.text
    assert client.post('/hotel/room-types', headers=h, json={'roomName': 'Suite'}).status_code == 409
    assert client.put('/hotel/room-types', headers=h, json={'id': kind, 'roomName': 'Suite'}).status_code == 409
    assert client.put('/hotel/room-types', headers=h, json={'id': kind, 'basePrice': 600}).status_code == 200
    assert client.post('/hotel/rooms', headers=h, json={'room_number': '201', 'room_type_id': kind}).status_code == 409


def test_disabled_types_block_new_single_booking_but_allow_existing_updates(client):
    h, db, body, kind = fixture(client, 'type-options-booking')
    row = seed(db, kind)
    assert save(client, h, []).status_code == 200
    allocation = deepcopy(body['allocations'][1])
    allocation.update({'guest_name': 'Synthetic enquiry', 'guest_email': '', 'guest_phone': '0000000000', 'room_type_name': 'Bulk fixture', 'nights': 2, 'booking_source_id': body['booking_source_id']})
    allocation.pop('key')
    response = client.post('/hotel/bookings', headers=h, json=allocation)
    assert response.status_code == 409, response.text
    response = client.put('/hotel/bookings/'+row['_id'], headers=h, json={'id': row['_id'], 'guest_phone': '0000000000'})
    assert response.status_code == 200, response.text
    assert client.put('/hotel/bookings/'+row['_id'], headers=h, json={'id': row['_id'], 'room_number': '102'}).status_code == 409


def test_revision_validation_and_business_isolation(client):
    h, db, _, kind = fixture(client, 'type-options-isolation')
    other, _, _, other_kind = fixture(client, 'type-options-other')
    assert save(client, h, ['not-in-catalogue']).status_code == 422
    assert save(client, h, ['deluxe', 'deluxe']).json()['selected'] == ['deluxe']
    assert client.put(PATH, headers=h, json={'selected': [], 'revision': 0}).status_code == 409
    assert client.get(PATH, headers=other).json()['activeRoomTypeIds'] == [other_kind]
    assert client.get(PATH).status_code == 401


def test_historical_property_contexts_share_business_selection(client, monkeypatch):
    from app.db import mongo, hotel_scope
    _, db, _, _ = fixture(client, 'type-options-properties')
    monkeypatch.setattr(hotel_scope, 'raw_database', mongo.get_runtime_motor_database)
    monkeypatch.setattr(options.room_types, 'get_runtime_motor_database', hotel_scope.get_hotel_database)
    for prop in ('a', 'b'):
        db['room_types'].insert_one({'_id': ObjectId(), '_property_id': prop, 'roomName': 'Deluxe'})
    token = hotel_scope.property_scope.set({'database': db.name, 'id': 'a', 'legacy': False})
    try:
        assert asyncio.run(options.save(db.name, [], 0, 'fixture'))['selected'] == []
    finally: hotel_scope.property_scope.reset(token)
    token = hotel_scope.property_scope.set({'database': db.name, 'id': 'b', 'legacy': False})
    try:
        assert asyncio.run(options.snapshot(db.name))['selected'] == []
        assert asyncio.run(options.save(db.name, ['suite'], 1, 'fixture'))['selected'] == ['suite']
    finally: hotel_scope.property_scope.reset(token)
