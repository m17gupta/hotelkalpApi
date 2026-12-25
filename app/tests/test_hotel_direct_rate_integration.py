"""Integrated creation/edit rates and manual previews use disposable stores."""
from copy import deepcopy

from app.tests.test_hotel_payment_policy import fixture


def test_creation_rate_survives_reviewed_edit_and_can_restore_defaults(client):
    h, db, bid, _ = fixture(client, 'creation-rate-integration')
    original = db['bookings'].find_one({'id': bid}) or db['bookings'].find_one({})
    payload = {
        'room_type_id': original['roomTypeId'], 'check_in': '2026-11-10',
        'check_out': '2026-11-12', 'adults': 2, 'children': 0,
        'nightly_rate_override': 800,
    }
    masters = deepcopy(list(db['room_types'].find()))
    result = client.post('/hotel/bookings/quote', headers=h, json=payload)
    assert result.status_code == 200, result.text
    quote = result.json()
    assert quote['roomTotal'] == 1600
    assert quote['rateOverride']['nightlyRate'] == 800
    # A saved creation offer is retained by the separate reviewed-edit flow.
    db['bookings'].update_one({'_id': original['_id']}, {'$set': {
        'nightlyRateOverride': 800, 'baseQuote': quote,
        'totalRoomCost': 1600, 'grandTotal': 1600,
    }})
    path = '/hotel/bookings/' + bid + '/edit-preview'
    retained = client.post(path, headers=h, json={'check_out': '2026-11-05'})
    assert retained.status_code == 200, retained.text
    assert retained.json()['roomTotal'] == 1600
    replaced = client.post(path, headers=h, json={
        'nightly_rate_override': 900, 'rate_override_reason': 'Reviewed offer',
    })
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()['roomTotal'] == 900
    restored = client.post(path, headers=h, json={
        'clear_rate_override': True, 'rate_override_reason': 'Restore defaults',
    })
    assert restored.status_code == 200, restored.text
    assert restored.json()['roomTotal'] == 100
    assert list(db['room_types'].find()) == masters
    assert db['hotel_booking_advances'].count_documents({}) == 0


def test_manual_preview_hash_is_stable_and_stale_save_writes_nothing(client, transactional_mongo):
    h, db, _, _ = fixture(client, 'manual-source-hash')
    payload = {
        'request_key': 'synthetic-direct-invoice', 'reference': 'Synthetic offer',
        'payer': {'name': 'Synthetic recipient'}, 'currency': 'INR',
        'lines': [{'description': 'Room offer', 'quantity': 2, 'unit_price': 800}],
        'gst_enabled': False, 'independent_charges': True,
    }
    route = '/hotel/invoices/manual'
    first = client.post(route + '/preview', headers=h, json=payload)
    assert first.status_code == 200, first.text
    doc = first.json()
    assert doc['billingKind'] == 'hotel'
    assert doc['data']['invoice']['totals']['total_payable'] == 1600
    reviewed = payload | {'expected_source_hash': doc['sourceHash']}
    repeat = client.post(route + '/preview', headers=h, json=reviewed)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()['sourceHash'] == doc['sourceHash']
    assert client.post(route, headers=h, json=reviewed | {'expected_source_hash': '0' * 64}).status_code == 409
    assert db['hotel_invoices'].count_documents({}) == 0
    assert client.post(route + '/preview', json=payload).status_code in (401, 403)
    assert client.post(route + '/preview', headers=h | {'x-tenant-db': 'foreign'}, json=payload).status_code == 403


def test_direct_food_preview_uses_food_tax_and_respects_kitchen_switch(client):
    from app.services.kalp_hotel.business_features import _HOTEL_FLAGS_CACHE

    h, db, _, _ = fixture(client, 'direct-food-preview')
    db['document_settings'].update_one({'_id': 'billing'}, {'$set': {
        'gstin': 'SYNTHETIC-REGISTRATION',
        'taxes.food.enabled': True, 'taxes.food.cgst_rate': 2.5,
        'taxes.food.sgst_rate': 2.5, 'taxes.hotel.cgst_rate': 9,
        'taxes.hotel.sgst_rate': 9,
    }})
    payload = {
        'billing_kind': 'food', 'request_key': 'synthetic-food-invoice',
        'reference': 'Synthetic meal', 'payer': {'name': 'Synthetic recipient'},
        'currency': 'INR', 'gst_enabled': True, 'independent_charges': True,
        'lines': [{'description': 'Meal', 'quantity': 1, 'unit_price': 100}],
    }
    result = client.post('/hotel/invoices/manual/preview', headers=h, json=payload)
    assert result.status_code == 200, result.text
    assert result.json()['billingKind'] == 'food'
    assert result.json()['data']['invoice']['totals']['total_payable'] == 105
    db['business_feature_controls'].insert_one({'_id': 'hotel', 'flags': {'kitchen': False}})
    _HOTEL_FLAGS_CACHE.clear()
    denied = client.post('/hotel/invoices/manual/preview', headers=h, json=payload)
    assert denied.status_code == 403, denied.text
    assert db['hotel_invoices'].count_documents({}) == 0


def test_creation_rate_requires_finance_authority_before_quote_work():
    import asyncio
    from types import SimpleNamespace

    import pytest
    from fastapi import HTTPException
    from app.api.routes.kalp_hotel.bookings import base_quote
    from app.schemas.kalp_hotel.bookings import BaseQuoteRequest

    payload = BaseQuoteRequest(
        room_type_id='synthetic-type', check_in='2026-11-10', check_out='2026-11-12',
        adults=2, nightly_rate_override=800,
    )
    with pytest.raises(HTTPException) as denied:
        asyncio.run(base_quote(payload, SimpleNamespace(permissions=['hotel.reservations.manage'])))
    assert denied.value.status_code == 403
