import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.services import travel_hotel_allocations as service
from app.db.hotel_scope import property_scope


def fixture():
    booking = {'revision': 1, 'status': 'draft', 'departure_date': '2027-04-10',
               'return_date': '2027-04-13', 'currency': 'INR',
               'travelers': [{'id': 'a', 'age_group': 'adult'}, {'id': 'b', 'age_group': 'adult'}]}
    payload = service.AllocationQuote(booking_revision=1, hotel_id='hotel', rooming={'r1': ['a', 'b']},
        group={'request_key': 'travel-test', 'reference': 'Trip', 'payer': {'name': 'Payer'},
               'booking_source_id': 'direct', 'expected_guests': 2,
               'allocations': [{'key': 'r1', 'room_type_id': 'type', 'guest_name': 'Guest',
                                'check_in': '2027-04-10', 'check_out': '2027-04-13', 'adults': 2}]})
    return booking, payload


def test_operated_room_plan_cannot_overlap_active_partner_stay():
    booking, payload = fixture()
    booking['supplier_stays'] = [{'status': 'confirmed', 'traveler_ids': ['a'],
                                  'check_in': '2027-04-10', 'check_out': '2027-04-12'}]
    with pytest.raises(HTTPException) as error:
        service.validate_rooming(booking, payload)
    assert error.value.status_code == 409
    booking['supplier_stays'][0]['status'] = 'cancelled'
    service.validate_rooming(booking, payload)


@pytest.mark.parametrize('change,code', [
    ('revision', 409), ('foreign', 422), ('duplicate', 422), ('occupancy', 422),
    ('outside', 422), ('guest_link', 422), ('infant', 422), ('cancelled', 409),
])
def test_rooming_rejects_stale_foreign_or_inconsistent_occupancy(change, code):
    booking, payload = fixture()
    if change == 'revision': booking['revision'] = 2
    if change == 'foreign': payload.rooming['r1'] = ['a', 'foreign']
    if change == 'duplicate': payload.rooming['r1'] = ['a', 'a']
    if change == 'occupancy': payload.group.allocations[0].adults = 1
    if change == 'outside': booking['return_date'] = '2027-04-11'
    if change == 'guest_link': payload.group.allocations[0].customer_id = 'travel-customer'
    if change == 'infant': booking['travelers'][1]['age_group'] = 'infant'
    if change == 'cancelled': booking['status'] = 'cancelled'
    with pytest.raises(HTTPException) as error:
        service.validate_rooming(booking, payload)
    assert error.value.status_code == code


def test_quote_reuses_hotel_business_without_property_scope(monkeypatch):
    booking, payload = fixture()
    session = SimpleNamespace(tenant_id='tenant', tenant_db_name='owned', permissions=['travel.bookings.manage', 'hotel.reservations.manage'])
    sql = SimpleNamespace(get=lambda *args: SimpleNamespace(mongo_db_name='owned', vertical_packs='cms,hotel,travel'))
    hotel = {'enabled': True, 'hotel_binding': {'mode': 'operated', 'property_id': 'p1'}}
    class Properties:
        async def find_one(self, query):
            assert query == {'_id': 'p1'}
            return {'_id': 'p1', 'includesLegacyRecords': False}
    monkeypatch.setattr(service.travel, 'database', lambda name: {'hotel_properties': Properties()})
    async def find(db, collection, identity):
        return deepcopy(booking if collection == 'travel_bookings' else hotel)
    monkeypatch.setattr(service.travel, 'find', find)
    @asynccontextmanager
    async def lock(name):
        assert name == 'owned'
        yield
    monkeypatch.setattr(service, 'inventory_lock', lock)
    fail = False
    async def plan(name, group, *, pricing_only):
        assert pricing_only is True
        assert property_scope.get() is None
        if fail: raise HTTPException(409, 'Inventory unavailable')
        return None, None, None, {'currency': 'INR', 'total': 100, 'hash': 'review'}
    monkeypatch.setattr(service.groups, 'plan', plan)
    async def run():
        nonlocal fail
        before = property_scope.get()
        result = await service.quote('booking', payload, session, sql)
        assert result['inventory_held'] is False and result['quote']['total'] == 100
        assert property_scope.get() == before
        fail = True
        with pytest.raises(HTTPException): await service.quote('booking', payload, session, sql)
        assert property_scope.get() == before
        fail = False
        hotel['hotel_binding']['mode'] = 'partner'
        with pytest.raises(HTTPException) as error: await service.quote('booking', payload, session, sql)
        assert error.value.status_code == 422
        hotel['hotel_binding']['mode'] = 'operated'
        assert (await service.quote('booking',payload,session,sql))['inventory_held'] is False
        session.permissions = ['travel.bookings.manage']
        with pytest.raises(HTTPException) as error: await service.quote('booking', payload, session, sql)
        assert error.value.status_code == 403
    asyncio.run(run())


def test_options_uses_business_inventory_and_excludes_internal_fields(monkeypatch):
    session = SimpleNamespace(tenant_id='tenant', tenant_db_name='owned', permissions=['travel.bookings.manage', 'hotel.reservations.manage'])
    sql = SimpleNamespace(get=lambda *args: SimpleNamespace(mongo_db_name='owned', vertical_packs='hotel,travel'))
    class Hotels:
        def find(self, query):
            assert query == {'enabled': {'$ne': False}, 'hotel_binding.mode': 'operated'}
            return self
        def limit(self, value): return self
        async def to_list(self, **kwargs):
            return [{'_id': 'own-hotel', 'name': 'Owned', 'hotel_binding': {'property_id': 'p1'}},
                    {'_id': 'other-hotel', 'name': 'Restricted', 'hotel_binding': {'property_id': 'p2'}}]
    class Properties:
        async def find_one(self, query):
            assert query == {'_id': 'p1'}  # Other property is rejected before inventory access.
            return {'_id': 'p1'}
    monkeypatch.setattr(service.travel, 'database', lambda name: {'hotels': Hotels(), 'hotel_properties': Properties()})
    async def find(*args): return {'revision': 7}
    monkeypatch.setattr(service.travel, 'find', find)
    async def types(name):
        assert property_scope.get() is None
        return [SimpleNamespace(id='type', name='Room', max_occupancy=2, currency='INR', is_test=False, sample_data=False, internal_notes='private')]
    async def sources(name):
        assert property_scope.get() is None
        return [{'id': 'direct', 'name': 'Direct', 'active': True}, {'id': 'old', 'name': 'Archived', 'active': False}]
    monkeypatch.setattr(service.room_types, 'list_all', types)
    monkeypatch.setattr(service.booking_sources, 'list_all', sources)
    async def run():
        before = property_scope.get()
        result = await service.options('booking', session, sql)
        assert result['booking_revision']==7
        assert [row['id'] for row in result['items']]==['own-hotel','other-hotel']
        assert all(row['room_types']==[{'id':'type','name':'Room','capacity':2,'currency':'INR'}] for row in result['items'])
        assert all(row['sources']==[{'id':'direct','name':'Direct'}] for row in result['items'])
        assert property_scope.get() == before
    asyncio.run(run())


def test_saved_plans_reject_overlapping_people_but_allow_adjacent_stays():
    _, plan = fixture()
    other = {'input': plan.model_dump(mode='json')}
    with pytest.raises(HTTPException) as overlap:
        service.ensure_no_overlaps(plan, [other])
    assert overlap.value.status_code == 409
    other['input']['group']['allocations'][0]['check_in'] = '2027-04-13'
    other['input']['group']['allocations'][0]['check_out'] = '2027-04-15'
    service.ensure_no_overlaps(plan, [other])
    other['input']['group']['allocations'][0]['check_in'] = '2027-04-10'
    other['input']['rooming']['r1'] = ['other-person']
    service.ensure_no_overlaps(plan, [other])


def test_guest_identity_is_explicit_and_property_scoped():
    traveler = {'id': 'a', 'name': 'Same name', 'email': 'same@example.invalid'}
    first = service.guest_identity('booking1', traveler, 'p1')
    assert first == service.guest_identity('booking1', traveler | {'name': 'Edited name'}, 'p1')
    assert first != service.guest_identity('booking2', traveler, 'p1')
    assert first != service.guest_identity('booking1', traveler, 'p2')
    assert first != service.guest_identity('booking1', traveler | {'id': 'b'}, 'p1')
    linked = traveler | {'customer_id': 'verified-travel-customer'}
    assert service.guest_identity('booking1', linked, 'p1') == service.guest_identity('booking2', linked | {'id': 'b'}, 'p1')
