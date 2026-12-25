"""Isolated synthetic DB fixtures, never the registered live hotel databases."""
import pytest
from bson import ObjectId
from fastapi import HTTPException
from app.tests.test_hotel_media_scope import setup
from app.api.routes.media import hotel


@pytest.mark.parametrize("slug", ["hotel-luxora", "hote-grand-eagle"])
def test_booking_links_individual_guests_and_keeps_profiles_and_documents(client, monkeypatch, slug):
    headers, db = setup(client, slug)
    room_type = ObjectId()
    db['room_types'].insert_one({'_id': room_type, 'roomName': 'Synthetic family', 'maxOccupancy': 3})
    db['rooms'].insert_one({'_id': ObjectId(), 'roomTypeId': str(room_type), 'roomNumber': 'TEST-101', 'status': 'available'})
    guests = []
    for index in range(3):
        response = client.post('/hotel/customers', headers=headers, json={'first_name': 'Synthetic', 'last_name': str(index), 'email': f'guest-{index}@example.invalid', 'phone': ''})
        assert response.status_code == 201, response.text
        guests.append(response.json()['id'])
    payload = {'guest_name': 'Ignored snapshot', 'guest_email': '', 'guest_phone': '', 'room_type_id': str(room_type), 'room_type_name': 'Synthetic family', 'check_in': '2027-01-10', 'check_out': '2027-01-12', 'nights': 2, 'adults': 2, 'children': 1, 'customer_id': guests[0], 'co_guests': [{'customerId': guests[1], 'kind': 'adult'}, {'customerId': guests[2], 'kind': 'child'}]}
    saved = client.post('/hotel/bookings', headers=headers, json=payload)
    assert saved.status_code == 201, saved.text
    booking_id = saved.json()['id']
    reloaded = client.get('/hotel/bookings/' + booking_id, headers=headers).json()
    assert reloaded['customerId'] == guests[0] and reloaded['coGuests'] == payload['co_guests']
    assert reloaded['guestName'] == 'Synthetic 0'
    for invalid in [
        {'co_guests': [{'customerId': guests[0], 'kind': 'adult'}]},
        {'co_guests': [{'customerId': str(ObjectId()), 'kind': 'adult'}]},
        {'adults': 4},
        {'children': 0},
    ]:
        denied = client.put('/hotel/bookings', headers=headers, json={'id': booking_id, **invalid})
        assert denied.status_code == 422, denied.text
    assert client.get('/hotel/bookings/' + booking_id, headers=headers | {'x-tenant-db': 'foreign'}).status_code == 403
    db['business_blueprints'].insert_one({'document_key': 'blueprint', 'payload': {'mediaConfiguration': {'selectedProvider': 'local'}}})
    async def unavailable(_): raise HTTPException(400, 'Local provider')
    monkeypatch.setattr(hotel, '_get_cloudinary_config', unavailable)
    for guest in guests:
        uploaded = client.post('/media/hotel/assets', headers=headers, data={'category': 'customer', 'related_id': guest, 'document_type': 'Other'}, files={'file': ('synthetic.pdf', b'%PDF-synthetic-only', 'application/pdf')})
        assert uploaded.status_code == 201, uploaded.text
    changed = client.put('/hotel/customers', headers=headers, json={'id': guests[1], 'first_name': 'Edited synthetic'})
    assert changed.status_code == 200, changed.text
    removed = client.put('/hotel/bookings', headers=headers, json={'id': booking_id, 'co_guests': [], 'adults': 1, 'children': 0})
    assert removed.status_code == 200 and removed.json()['coGuests'] == []
    assert db['hotel_guests'].count_documents({}) == 3
    assert db['customers'].count_documents({}) == 0
    assert db['media'].count_documents({'category': 'customer', 'visibility': 'private'}) == 3
    assert client.get('/hotel/customers/' + guests[1], headers=headers).json()['firstName'] == 'Edited synthetic'
