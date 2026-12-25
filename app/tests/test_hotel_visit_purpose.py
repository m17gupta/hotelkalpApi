"""Explicit purpose writes roundtrip without classifying or changing old bookings."""
import asyncio
from copy import deepcopy

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.models.kalp_hotel.bookings import KalpHotelBooking
from app.schemas.kalp_hotel.bookings import UpdateBookingRequest
from app.schemas.kalp_hotel.visit_purpose import VISIT_PURPOSE_NAMES
from app.services.kalp_hotel import bookings
from app.tests.test_hotel_payment_policy import fixture as booking_fixture


@pytest.mark.parametrize('purpose', list(VISIT_PURPOSE_NAMES))
def test_allowed_values_roundtrip_model_and_canonical_normalizer(purpose):
    payload = {'visitPurpose': purpose, 'status': 'confirmed'}
    assert bookings.normalize_visit_purpose(payload, creating=True) == {'visit_purpose': purpose, 'status': 'confirmed'}
    assert payload == {'visitPurpose': purpose, 'status': 'confirmed'}
    model = KalpHotelBooking(**payload)
    assert model.model_dump(by_alias=True)['visitPurpose'] == purpose
    assert model.model_dump()['visit_purpose'] == purpose


@pytest.mark.parametrize('value', ['wedding', '', True, [], {'purpose': 'business'}])
def test_invalid_purposes_fail_at_direct_application_boundary_before_read(monkeypatch, value):
    def unexpected(*_args): raise AssertionError('Purpose rejected before store access')
    monkeypatch.setattr(bookings, 'inventory_lock', unexpected)
    for call in (bookings.create('fixture', {'visit_purpose': value}), bookings.update('fixture', 'one', {'visitPurpose': value})):
        with pytest.raises(HTTPException) as error: asyncio.run(call)
        assert error.value.status_code == 422


def test_absent_and_null_create_preserve_old_shape_and_update_clear_is_explicit():
    original = {'guest_name': 'Fixture', 'status': 'confirmed'}
    assert bookings.normalize_visit_purpose(original, creating=True) == original
    assert bookings.normalize_visit_purpose(original | {'visitPurpose': None}, creating=True) == original
    assert bookings.normalize_visit_purpose({'visitPurpose': None}) == {'visit_purpose': None}
    assert 'visitPurpose' not in KalpHotelBooking().model_dump(by_alias=True)
    assert 'visit_purpose' not in UpdateBookingRequest(id='one').model_dump()
    with pytest.raises(HTTPException): bookings.normalize_visit_purpose({'visitPurpose': 'event', 'visit_purpose': 'business'})
    with pytest.raises(ValidationError): UpdateBookingRequest(id='one', visitPurpose='event', visit_purpose='business')


def test_create_update_clear_and_retry_preserve_quote_and_foreign_scope(client):
    headers, db, original_id, _ = booking_fixture(client, 'visit-purpose')
    original = deepcopy(db['bookings'].find_one({'id': original_id}) or db['bookings'].find_one({'_id': original_id}))
    assert original and 'visitPurpose' not in original
    kind = db['room_types'].find_one({})
    body = {'guest_name': 'Purpose fixture', 'guest_email': 'purpose@example.invalid', 'guest_phone': '0000000000',
            'room_type_id': str(kind['_id']), 'room_type_name': 'Fixture room', 'room_number': '101',
            'check_in': '2026-11-05', 'check_out': '2026-11-06', 'nights': 1, 'adults': 1,
            'total_room_cost': 100, 'total_meal_cost': 0, 'grand_total': 100, 'status': 'confirmed', 'visitPurpose': 'business'}
    first = client.post('/hotel/bookings', headers=headers | {'Idempotency-Key': 'purpose-create-one'}, json=body)
    assert first.status_code == 201, first.text
    identity = first.json()['id']
    assert first.json()['visitPurpose'] == 'business'
    stored = db['bookings'].find_one({'id': identity}) or db['bookings'].find_one({'_id': identity})
    assert stored['visitPurpose'] == 'business' and 'visit_purpose' not in stored
    saved_quote = {key: stored.get(key) for key in ('grandTotal', 'totalRoomCost', 'currency', 'baseQuote', 'checkIn', 'checkOut', 'roomNumber')}
    for prefix in ('/hotel',):
        assert client.get(prefix + '/bookings/' + identity, headers=headers).json()['visitPurpose'] == 'business'
    update = client.put('/hotel/bookings', headers=headers, json={'id': identity, 'visit_purpose': 'conference'})
    assert update.status_code == 200 and update.json()['visitPurpose'] == 'conference', update.text
    cleared = client.put('/hotel/bookings/' + identity, headers=headers, json={'id': identity, 'visitPurpose': None})
    assert cleared.status_code == 200 and 'visitPurpose' not in cleared.json(), cleared.text
    stored = db['bookings'].find_one({'id': identity}) or db['bookings'].find_one({'_id': identity})
    assert stored.get('visitPurpose') is None
    assert {key: stored.get(key) for key in saved_quote} == saved_quote
    assert (db['bookings'].find_one({'id': original_id}) or db['bookings'].find_one({'_id': original_id})) == original
    rejected = client.put('/hotel/bookings', headers=headers, json={'id': identity, 'visitPurpose': 'invented'})
    assert rejected.status_code == 422
    assert client.put('/hotel/bookings', headers=headers | {'x-tenant-db': 'foreign'}, json={'id': identity, 'visitPurpose': 'business'}).status_code == 403
    assert client.put('/hotel/bookings', json={'id': identity, 'visitPurpose': 'business'}).status_code in (401, 403)
    options = client.get('/hotel/bookings/capabilities', headers=headers).json()
    assert options['visitPurposeContractVersion'] == 'hotel.visit-purpose.v1'
    assert {row['value'] for row in options['visitPurposeOptions']} == set(VISIT_PURPOSE_NAMES)
    # Unclassified new creates retain the same idempotent payload with an explicit null.
    body.pop('visitPurpose')
    body.update(check_in='2026-11-07', check_out='2026-11-08')
    request_headers = headers | {'Idempotency-Key': 'purpose-legacy-retry'}
    before = client.post('/hotel/bookings', headers=request_headers, json=body)
    retry = client.post('/hotel/bookings', headers=request_headers, json=body | {'visitPurpose': None})
    assert before.status_code == retry.status_code == 201, retry.text
    assert before.json()['id'] == retry.json()['id'] and 'visitPurpose' not in retry.json()
