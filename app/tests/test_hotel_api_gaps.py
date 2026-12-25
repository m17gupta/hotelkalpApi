"""Synthetic HTTP contracts for mobile API gaps; no live network or data."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from bson import ObjectId
import pytest
from app.tests.test_hotel_bulk_booking import fixture as base_fixture
from app.tests.test_hotel_meal_controls import plan as meal_plan


def fixture(client, slug):
    result = base_fixture(client, slug)
    result[1]['hotel_settings'].insert_one({'_id': ObjectId(), 'useFloors': True})
    return result


def single(kind, **extra):
    return {'room_type_id': kind, 'room_number': '101', 'check_in': '2027-01-01',
            'check_out': '2027-01-03', 'adults': 4, 'children': 0, **extra}


def booking(client, headers, request, key='gap-booking-request'):
    q = client.post('/hotel/bookings/quote', headers=headers, json=request)
    assert q.status_code == 200, q.text
    body = request | {'guest_name': '', 'guest_email': '', 'guest_phone': '', 'room_type_name': 'Fixture',
        'registration_pending': True, 'nights': 2, 'status': 'confirmed', 'apply_base_quote': True,
        'base_quote_hash': q.json()['quoteHash']}
    return client.post('/hotel/bookings', headers=headers | {'Idempotency-Key': key}, json=body), body, q.json()


def coupon(client, headers, **changes):
    now = datetime.now(UTC)
    policy = {'code': 'FIXTURE', 'description': 'Synthetic test discount', 'active': True,
        'currency': 'INR', 'discount_type': 'fixed', 'value': 100, 'applies_to': 'room',
        'starts_at': (now - timedelta(days=1)).isoformat(), 'expires_at': (now + timedelta(days=1)).isoformat(), **changes}
    response = client.post('/hotel/coupons', headers=headers, json=policy)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.parametrize('quantity,expected', [(None, 1600), (40, 16000), (1, 400), (0, 0)])
def test_independent_meals_persist_exact_quote_and_legacy_omission(client, quantity, expected):
    h, db, body, kind = fixture(client, 'gaps-meal-' + str(quantity).lower())
    meal = meal_plan(client, h)
    request = single(kind, meal_plan_id=meal)
    if quantity is not None: request['meal_quantity'] = quantity
    saved, payload, q = booking(client, h, request)
    assert saved.status_code == 201, saved.text
    assert q['mealTotal'] == expected and q['mealQuantity'] == (4 if quantity is None else quantity)
    assert saved.json()['totalMealCost'] == expected
    assert saved.json()['grandTotal'] == q['total'] == 1800 + expected
    assert saved.json()['baseQuote']['mealQuantity'] == q['mealQuantity']
    assert client.post('/hotel/bookings', headers=h | {'Idempotency-Key': 'gap-booking-request'}, json=payload).json()['id'] == saved.json()['id']
    assert db['bookings'].count_documents({}) == 1


@pytest.mark.parametrize('quantity', [-1, 1.5, True, '40', 10001])
def test_invalid_meal_quantities_fail_validation(client, quantity):
    h, _, _, kind = fixture(client, 'gaps-invalid-meal-' + str(quantity).replace('.', '-').lower())
    assert client.post('/hotel/bookings/quote', headers=h, json=single(kind, meal_quantity=quantity)).status_code == 422


def test_meals_require_plan_and_review_and_preserve_count_on_edit(client):
    h, db, _, kind = fixture(client, 'gaps-meal-review')
    assert client.post('/hotel/bookings/quote', headers=h, json=single(kind, meal_quantity=40)).status_code == 422
    saved, payload, q = booking(client, h, single(kind, meal_plan_id=meal_plan(client, h), meal_quantity=40))
    assert saved.status_code == 201, saved.text
    bid = saved.json()['id']
    assert client.put('/hotel/bookings', headers=h, json={'id': bid, 'meal_quantity': 0}).status_code == 422
    payload['apply_base_quote'] = False
    assert client.post('/hotel/bookings', headers=h | {'Idempotency-Key': 'new-unreviewed-key'}, json=payload).status_code == 422
    preview = client.post(f'/hotel/bookings/{bid}/edit-preview', headers=h, json={'check_out': '2027-01-04'})
    assert preview.status_code == 200, preview.text
    assert preview.json()['mealTotal'] == 24000 and preview.json()['quote']['mealQuantity'] == 40
    zero = client.post(f'/hotel/bookings/{bid}/edit-preview', headers=h, json={'meal_quantity': 0})
    assert zero.status_code == 200, zero.text
    assert zero.json()['mealTotal'] == 0


def test_group_meal_count_is_per_allocation_not_multiplied(client, transactional_mongo):
    h, db, body, _ = fixture(client, 'gaps-group-meals')
    meal = meal_plan(client, h)
    for i, row in enumerate(body['allocations']): row.update(meal_plan_id=meal, meal_quantity=40 if i == 0 else 0)
    q = client.post('/hotel/reservation-groups/quote', headers=h, json=body)
    assert q.status_code == 200, q.text
    assert q.json()['total'] == 18400
    saved = client.post('/hotel/reservation-groups', headers=h, json=body | {'quote_hash': q.json()['hash']})
    assert saved.status_code == 201, saved.text
    records = list(db['bookings'].find({}))
    assert sum(row['totalMealCost'] for row in records) == 16000
    assert sorted(row['mealQuantity'] for row in records) == [0, 40]


def test_floor_exists_without_room_and_reconciles_exact_legacy_labels(client):
    h, db, _, kind = fixture(client, 'gaps-floors')
    db['rooms'].update_one({'roomNumber': '101'}, {'$set': {'floor': 'Ground'}})
    before = list(db['rooms'].find({}))
    initial = client.get('/hotel/floors', headers=h).json()
    assert initial['legacyLabels'] == ['Ground'] and initial['items'] == []
    created = client.post('/hotel/floors', headers=h, json={'label': 'Mezzanine', 'display_name': 'Mezzanine'})
    assert created.status_code == 201, created.text
    floor = created.json()['item']
    assert list(db['rooms'].find({})) == before
    assert client.post('/hotel/floors', headers=h, json={'label': 'Mezzanine'}).json()['item']['id'] == floor['id']
    reconciled = client.post('/hotel/floors/reconcile', headers=h, json={'revision': 1})
    assert reconciled.status_code == 200, reconciled.text
    assert {x['label'] for x in reconciled.json()['items']} == {'Ground', 'Mezzanine'}
    assert list(db['rooms'].find({})) == before
    assert client.post('/hotel/floors/reconcile', headers=h, json={'revision': 2}).json()['revision'] == 2
    changed = client.put('/hotel/floors/' + floor['id'], headers=h, json={'revision': 2, 'display_name': 'Upper lobby', 'active': True, 'sort_order': 1})
    assert changed.status_code == 200, changed.text
    result = client.post('/hotel/rooms', headers=h, json={'room_number': '301', 'room_type_id': kind, 'floor_id': floor['id']})
    assert result.status_code == 201, result.text
    assert result.json()['floor'] == 'Mezzanine' and result.json()['floorId'] == floor['id']
    assert client.post('/hotel/rooms', headers=h, json={'room_number': '301', 'room_type_id': kind}).status_code == 409


def range_request(kind, **changes):
    return {'start': '101', 'count': 4, 'metadata': {'room_type_id': kind, 'readiness': 'Ready'}, **changes}


def test_fixed_range_updates_preserve_identity_history_and_explicit_fields(client, transactional_mongo):
    h, db, _, kind = fixture(client, 'gaps-range')
    old = list(db['rooms'].find({}))
    db['rooms'].update_one({'roomNumber': '101'}, {'$set': {'notes': 'Keep', 'floor': 'G', 'amenityIds': ['historic']}})
    db['bookings'].insert_one({'_id': 'historical', 'roomNumber': '101', 'status': 'cancelled'})
    payload = range_request(kind)
    preview = client.post('/hotel/rooms/range/preview', headers=h, json=payload)
    assert preview.status_code == 200, preview.text
    assert preview.json()['createCount'] == preview.json()['updateCount'] == 2
    request = payload | {'request_key': 'range-overlap-key', 'preview_hash': preview.json()['previewHash']}
    saved = client.post('/hotel/rooms/range', headers=h, json=request)
    assert saved.status_code == 200, saved.text
    assert [row['number'] for row in saved.json()['items']] == ['101', '102', '103', '104']
    assert saved.json()['confirmedCount'] == 4
    assert [row['id'] for row in saved.json()['items'][:2]] == [str(row['_id']) for row in old]
    row = db['rooms'].find_one({'roomNumber': '101'})
    assert row['notes'] == 'Keep' and row['floor'] == 'G' and row['amenityIds'] == ['historic']
    assert db['bookings'].count_documents({}) == 1
    assert client.post('/hotel/rooms/range', headers=h, json=request).json() == saved.json()
    assert client.get('/hotel/rooms/range/status?request_key=range-overlap-key', headers=h).json() == saved.json()
    assert db['rooms'].count_documents({}) == 4
    assert client.post('/hotel/rooms/range', headers=h, json=request | {'count': 5}).status_code == 409
    all_existing = client.post('/hotel/rooms/range/preview', headers=h, json=payload).json()
    assert all_existing['updateCount'] == 4 and all_existing['createCount'] == 0
    updated = client.post('/hotel/rooms/range', headers=h, json=payload | {'request_key': 'range-existing-key', 'preview_hash': all_existing['previewHash']})
    assert updated.status_code == 200, updated.text
    assert [row['id'] for row in updated.json()['items']] == [row['id'] for row in saved.json()['items']]
    all_new = client.post('/hotel/rooms/range/preview', headers=h, json=range_request(kind, start='301', count=10)).json()
    assert all_new['createCount'] == 10 and all_new['items'][-1]['number'] == '310'
    created = client.post('/hotel/rooms/range', headers=h, json=range_request(kind, start='301', count=10) | {
        'request_key': 'range-new-key', 'preview_hash': all_new['previewHash']})
    assert created.status_code == 200, created.text
    assert created.json()['confirmedCount'] == 10 and db['rooms'].count_documents({}) == 14
    assert db['rooms'].find_one({'roomNumber': '311'}) is None


def test_range_stale_preview_transaction_failure_and_retry(client, transactional_mongo, monkeypatch):
    h, db, _, kind = fixture(client, 'gaps-range-failure')
    payload = range_request(kind)
    q = client.post('/hotel/rooms/range/preview', headers=h, json=payload).json()
    request = payload | {'request_key': 'range-failure-key', 'preview_hash': q['previewHash']}
    db['rooms'].update_one({'roomNumber': '101'}, {'$set': {'notes': 'Concurrent edit'}})
    assert client.post('/hotel/rooms/range', headers=h, json=request).status_code == 409
    request['preview_hash'] = client.post('/hotel/rooms/range/preview', headers=h, json=payload).json()['previewHash']
    before = list(db['rooms'].find({}))
    receipts = transactional_mongo[db.name]['hotel_command_receipts']
    original = receipts.insert_one
    async def fail(*args, **kwargs): raise RuntimeError('Synthetic receipt failure')
    monkeypatch.setattr(receipts, 'insert_one', fail)
    result = client.post('/hotel/rooms/range', headers=h, json=request)
    assert result.status_code == 503, result.text
    assert list(db['rooms'].find({})) == before
    assert client.get('/hotel/rooms/range/status?request_key=range-failure-key', headers=h).json()['status'] == 'not_received'
    monkeypatch.setattr(receipts, 'insert_one', original)
    assert client.post('/hotel/rooms/range', headers=h, json=request).status_code == 200


def test_coupon_eligibility_authoritative_discount_and_usage_retry(client, transactional_mongo):
    h, db, _, kind = fixture(client, 'gaps-coupon')
    coupon(client, h, max_total_uses=1)
    assert len(client.get('/hotel/bookings/coupons', headers=h).json()['items']) == 1
    saved, body, q = booking(client, h, single(kind, coupon_code='fixture', meal_plan_id=meal_plan(client, h), meal_quantity=40))
    assert saved.status_code == 201, saved.text
    assert q['roomTotal'] == 1700 and q['mealTotal'] == 16000 and q['total'] == 17700
    assert q['coupon']['amount'] == 100 and q['coupon']['source'] == 'hotel_coupon'
    assert client.post('/hotel/bookings', headers=h | {'Idempotency-Key': 'gap-booking-request'}, json=body).json()['id'] == saved.json()['id']
    assert db['hotel_coupons'].find_one({})['usedCount'] == db['hotel_coupon_uses'].count_documents({}) == 1
    assert client.post('/hotel/bookings/quote', headers=h, json=single(kind, coupon_code='FIXTURE')).status_code == 409
    assert client.post('/hotel/bookings/quote', headers=h, json=single(kind, coupon_code='MISSING')).status_code == 422
    assert client.post('/hotel/bookings/quote', headers=h, json=single(kind, coupon_code='FIXTURE', manual_adjustment=-10, manual_adjustment_reason='Double')).status_code == 422


def test_coupon_capacity_race_rolls_back_entire_group(client, transactional_mongo):
    h, db, body, _ = fixture(client, 'gaps-coupon-limit')
    coupon(client, h, max_total_uses=1)
    for row in body['allocations']: row['coupon_code'] = 'FIXTURE'
    q = client.post('/hotel/reservation-groups/quote', headers=h, json=body)
    assert q.status_code == 200, q.text
    saved = client.post('/hotel/reservation-groups', headers=h, json=body | {'quote_hash': q.json()['hash']})
    assert saved.status_code == 409, saved.text
    assert db['bookings'].count_documents({}) == db['hotel_coupon_uses'].count_documents({}) == 0
    assert db['hotel_coupons'].find_one({})['usedCount'] == 0


@pytest.mark.parametrize('changes', [
    {'active': False}, {'currency': 'USD'}, {'min_nights': 4}, {'minimum_room_total': 5000},
    {'stay_from': '2028-01-01'}, {'expires_at': '2020-01-02T00:00:00Z', 'starts_at': '2020-01-01T00:00:00Z'},
])
def test_coupon_policy_rejections(client, changes):
    h, _, _, kind = fixture(client, 'gaps-coupon-policy')
    coupon(client, h, **changes)
    assert client.post('/hotel/bookings/quote', headers=h, json=single(kind, coupon_code='FIXTURE')).status_code == 422


def test_estimate_room_and_meal_quantities_saved_without_inventory_claim(client):
    h, db, _, kind = fixture(client, 'gaps-estimates')
    request = {'check_in': '2027-01-01', 'check_out': '2027-01-03', 'lines': [
        {'key': 'line1', 'room_type_id': kind, 'room_count': 6, 'adults': 4,
         'meal_plan_id': meal_plan(client, h), 'meal_quantity': 40}]}
    q = client.post('/hotel/bookings/estimates/quote', headers=h, json=request)
    assert q.status_code == 200, q.text
    result = q.json()
    assert result['total'] == 22000 and result['pricingOnly'] and not result['availabilityChecked']
    assert result['lines'][0]['mealQuantity'] == 40
    saved = client.post('/hotel/bookings/estimates', headers=h, json=request | {'request_key': 'estimate-fixture', 'quote_hash': result['quoteHash']})
    assert saved.status_code == 201, saved.text
    assert client.get('/hotel/bookings/estimates/estimate-fixture', headers=h).json()['quote'] == result
    assert db['bookings'].count_documents({}) == 0 and db['rooms'].count_documents({}) == 2
    assert db['hotel_estimates'].count_documents({}) == 1


def test_new_surfaces_deny_foreign_tenant_and_unknown_ids(client):
    h, db, _, kind = fixture(client, 'gaps-owner')
    other, otherdb, _, otherkind = fixture(client, 'gaps-other')
    floor = client.post('/hotel/floors', headers=h, json={'label': 'Private'}).json()['item']
    coupon(client, h)
    assert client.get('/hotel/floors', headers=other).json()['items'] == []
    assert client.get('/hotel/coupons', headers=other).json()['items'] == []
    assert client.get('/hotel/floors', headers=h | {'x-tenant-db': otherdb.name}).status_code == 403
    assert client.post('/hotel/rooms', headers=other, json={'room_number': '301', 'room_type_id': otherkind, 'floor_id': floor['id']}).status_code == 422
    assert client.post('/hotel/bookings/quote', headers=other, json=single(otherkind, coupon_code='FIXTURE')).status_code == 422
    for path in ['/hotel/floors', '/hotel/coupons', '/hotel/bookings/coupons']:
        assert client.get(path).status_code in (401, 403)


def test_meal_coupon_invoice_uses_net_totals_once_before_configured_tax(client, transactional_mongo):
    from app.services.billing_defaults import BillingSettings
    h, db, _, kind = fixture(client, 'gaps-invoice')
    coupon(client, h, discount_type='percent', value=10)
    saved, _, quoted = booking(client, h, single(kind, meal_plan_id=meal_plan(client, h), meal_quantity=40, coupon_code='FIXTURE'))
    assert saved.status_code == 201, saved.text
    bid = saved.json()['id']
    db['bookings'].update_one({'_id': bid}, {'$set': {'guestName': 'Synthetic Guest'}})
    db['hotel_settings'].update_one({}, {'$set': {'name': 'Synthetic Hotel', 'address': 'Fixture address', 'city': 'Fixture city'}})
    settings = BillingSettings().model_dump()
    settings.update(revision=1, gstin='SYNTHETIC-TEST-ONLY', logoMode='none')
    settings['taxes']['hotel'].update(enabled=True, cgst_rate=2.5, sgst_rate=2.5)
    db['document_settings'].insert_one({'_id': 'billing', **settings})
    draft = client.post('/hotel/booking-invoices/' + bid, headers=h)
    assert draft.status_code == 200, draft.text
    invoice = draft.json()['data']['invoice']
    assert quoted['total'] == 17620 and invoice['totals']['total_payable'] == 18501
    assert invoice['pricing_evidence']['coupon']['amount'] == 180
    assert invoice['stay']['meal_quantity'] == 40
    assert invoice['items'][1]['description'].startswith('40 meal guests')


def test_inventory_integrity_and_no_phantom_rooms(client):
    h, db, _, kind = fixture(client, 'gaps-integrity')
    for room in db['rooms'].find({}):
        db['rooms'].update_one({'_id': room['_id']}, {'$set': {'roomTypeId': 'retired-type'}})
    db['room_types'].update_one({'_id': ObjectId(kind)}, {'$set': {'defaultOccupancy': None}})
    issues = client.get('/hotel/rooms/integrity', headers=h)
    assert issues.status_code == 200, issues.text
    assert len([row for row in issues.json()['issues'] if row['code'] == 'MISSING_ROOM_TYPE']) == 2
    assert any(row['code'] == 'NORMAL_OCCUPANCY_UNCONFIGURED' for row in issues.json()['issues'])
    quote = client.post('/hotel/bookings/quote', headers=h, json=single(kind, room_number='')).json()
    assert quote['occupancyBasis'] == 'legacy-max-fallback'
    saved, _, _ = booking(client, h, single(kind, room_number=''))
    assert saved.status_code == 409, saved.text
    assert db['bookings'].count_documents({}) == 0


def test_floor_feature_off_and_standalone_range_fail_closed(client, monkeypatch):
    from app.services.kalp_hotel import room_ranges
    from fastapi import HTTPException
    h, db, _, kind = fixture(client, 'gaps-disabled')
    db['hotel_settings'].update_one({}, {'$set': {'useFloors': False}})
    assert client.get('/hotel/floors', headers=h).json()['enabled'] is False
    assert client.post('/hotel/floors', headers=h, json={'label': 'New'}).status_code == 403
    payload = range_request(kind)
    q = client.post('/hotel/rooms/range/preview', headers=h, json=payload).json()
    async def unavailable(*args): raise HTTPException(503, 'Transaction-capable database required.')
    monkeypatch.setattr(room_ranges, 'require_transactions', unavailable)
    before = list(db['rooms'].find({}))
    response = client.post('/hotel/rooms/range', headers=h, json=payload | {'request_key': 'standalone-range', 'preview_hash': q['previewHash']})
    assert response.status_code == 503 and not response.json()['outcomeUncertain']
    assert list(db['rooms'].find({})) == before


def test_historical_property_headers_share_business_catalogs(client):
    h, db, _, kind = fixture(client, 'gaps-property')
    from app.db.models import UserModel
    from app.db.session import get_session_factory
    from app.core.config import get_settings
    from sqlalchemy import select
    with get_session_factory(get_settings().database_url)() as sql:
        user = sql.scalar(select(UserModel).where(UserModel.email == 'gaps-property@example.test'))
        user.istenantowner = True
        sql.commit()
    db['hotel_properties'].insert_many([{'_id':'one','name':'One'},{'_id':'two','name':'Two'}])
    one, two = h | {'x-hotel-property-id': 'one'}, h | {'x-hotel-property-id': 'two'}
    floor_one = client.post('/hotel/floors', headers=one, json={'label':'Ground'})
    assert floor_one.status_code == 201, floor_one.text
    repeated=client.post('/hotel/floors', headers=two, json={'label':'Ground'})
    assert repeated.status_code==201 and repeated.json()['item']['id']==floor_one.json()['item']['id']
    assert len(client.get('/hotel/floors',headers=two).json()['items'])==1
    c1 = coupon(client, one)
    assert client.get('/hotel/coupons', headers=two).json()['items'][0]['id'] == c1['id']
    assert client.get('/hotel/floors', headers=h).status_code == 200
    assert client.get('/hotel/floors', headers=h | {'x-hotel-property-id':'foreign'}).status_code == 200
    assert client.put('/hotel/floors/'+floor_one.json()['item']['id'], headers=two, json={
        'revision':1,'display_name':'Business floor','active':True,'sort_order':0}).status_code == 200
    assert client.get('/hotel/floors', headers=h | {'x-tenant-db':'foreign'}).status_code == 403


def test_room_and_finance_permission_boundaries_remain_independent(client):
    from app.core.security import SessionContext, get_current_session
    from app.db.models import TenantModel, UserModel
    from app.db.session import get_session_factory
    from app.core.config import get_settings
    from sqlalchemy import select
    h, db, _, kind = fixture(client, 'gaps-role')
    with get_session_factory(get_settings().database_url)() as sql:
        tenant = sql.scalar(select(TenantModel).where(TenantModel.slug == 'gaps-role'))
        user = sql.scalar(select(UserModel).where(UserModel.tenant_id == tenant.id))
        session = SessionContext(user_id=user.id, email=user.email, tenant_id=tenant.id, tenant_slug=tenant.slug,
            tenant_db_name=tenant.mongo_db_name, agency_id=tenant.agency_id, role='tenant_admin',
            permissions=['hotel.rooms.read', 'hotel.reservations.read', 'hotel.reservations.manage'])
    client.app.dependency_overrides[get_current_session] = lambda: session
    try:
        assert client.get('/hotel/floors', headers=h).status_code == 200
        assert client.post('/hotel/floors', headers=h, json={'label': 'Denied'}).status_code == 403
        assert client.post('/hotel/rooms/range/preview', headers=h, json=range_request(kind)).status_code == 403
        assert client.get('/hotel/coupons', headers=h).status_code == 403
        assert client.get('/hotel/bookings/coupons', headers=h).status_code == 200
        assert client.post('/hotel/bookings/quote', headers=h, json=single(kind, manual_adjustment=-1, manual_adjustment_reason='Denied')).status_code == 403
        session.role = 'hotel_housekeeping'
        assert client.get('/hotel/floors', headers=h).status_code == 403
    finally:
        client.app.dependency_overrides.pop(get_current_session, None)


def test_unassigned_quote_roundtrip_and_alias_capabilities(client):
    h, db, _, kind = fixture(client, 'gaps-unassigned')
    saved, _, q = booking(client, h, single(kind, room_number='', adults=2, meal_quantity=0))
    assert saved.status_code == 201, saved.text
    assert saved.json()['status'] == 'pending' and saved.json()['grandTotal'] == q['total']
    for path in ['/rooms/capabilities', '/bookings/capabilities', '/floors']:
        assert client.get('/hotel' + path, headers=h).status_code == 200
        assert client.get('/hotel' + path).status_code in (401, 403)


def test_estimate_manual_adjustment_is_line_total_with_exact_cent_split(client):
    h, db, _, kind = fixture(client, 'gaps-estimate-adjustment')
    request = {'check_in': '2027-01-01', 'check_out': '2027-01-03', 'lines': [
        {'key': 'line1', 'room_type_id': kind, 'room_count': 3, 'adults': 3,
         'manual_adjustment': -100, 'manual_adjustment_reason': 'Agreed line discount'}]}
    response = client.post('/hotel/bookings/estimates/quote', headers=h, json=request)
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 2900
    assert [row['quote']['manualAdjustment'] for row in response.json()['lines'][0]['allocations']] == [-33.34, -33.33, -33.33]
    request['lines'][0]['manual_adjustment_reason'] = ''
    assert client.post('/hotel/bookings/estimates/quote', headers=h, json=request).status_code == 422
