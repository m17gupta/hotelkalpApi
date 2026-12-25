"""Travel rooming plans use the existing, property-scoped Hotel quote authority."""
from datetime import date, datetime, UTC
from fastapi import HTTPException
from pydantic import Field
from app.db.models import TenantModel
from app.schemas.kalp_hotel.reservation_groups import ReservationGroupInput
from app.services import travel_lifecycle as travel
from app.services.kalp_hotel import reservation_groups as groups
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.repositories.kalp_hotel import room_types, booking_sources


def allocation_authority(session, sql):
    if not {'travel.bookings.manage', 'hotel.reservations.manage'}.issubset(set(session.permissions or [])):
        raise HTTPException(403, 'Travel and Hotel reservation permissions are required.')
    tenant = sql.get(TenantModel, session.tenant_id)
    if not tenant or tenant.mongo_db_name != session.tenant_db_name or 'hotel' not in str(tenant.vertical_packs or '').replace(',', ' ').split():
        raise HTTPException(403, 'Select a registered business with Hotel enabled.')


async def options(identity, session, sql):
    """Minimal room/source choices for properties this reservation agent can manage."""
    allocation_authority(session, sql)
    db = travel.database(session.tenant_db_name)
    booking = await travel.find(db, 'travel_bookings', identity)
    hotels = await db['hotels'].find({'enabled': {'$ne': False}, 'hotel_binding.mode': 'operated'}).limit(1001).to_list(length=1001)
    if len(hotels) > 1000:
        raise HTTPException(409, 'Narrow the hotel catalogue before planning allocations.')
    items = []
    for hotel in hotels:
        property_id = (hotel.get('hotel_binding') or {}).get('property_id') or 'business'
        types = await room_types.list_all(session.tenant_db_name)
        sources = await booking_sources.list_all(session.tenant_db_name)
        items.append({'id': str(hotel['_id']), 'name': hotel.get('name') or hotel.get('hotelName'),
            'property_id': property_id,
            'room_types': [{'id': kind.id, 'name': kind.name, 'capacity': kind.max_occupancy,
                            'currency': kind.currency} for kind in types if not kind.is_test and not kind.sample_data],
            'sources': [{'id': source['id'], 'name': source['name']} for source in sources if source['active']]})
    return {'booking_revision': booking['revision'], 'items': items}


class AllocationQuote(travel.Strict):
    booking_revision: int = Field(ge=1)
    hotel_id: str = Field(min_length=1, max_length=120)
    group: ReservationGroupInput
    # Room key -> existing Travel traveler IDs. Hotel guest IDs are separate.
    rooming: dict[str, list[str]] = Field(min_length=1, max_length=30)


class SaveAllocation(travel.Strict):
    plan: AllocationQuote
    review_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    expected_revision: int = Field(default=0, ge=0)


class PlanRevision(travel.Strict):
    expected_revision: int = Field(ge=1)


def plan_view(doc, booking):
    fields = ('id', 'booking_id', 'property_id', 'hotel_id', 'revision', 'status', 'input',
              'estimate', 'createdAt', 'updatedAt')
    return {key: doc[key] for key in fields} | {
        'needs_review': doc['status'] == 'planned' and doc['input']['booking_revision'] != booking['revision'], 'inventory_held': doc['status'] == 'reserved',
        'guest_links': doc.get('guest_links', {}), 'reservation': doc.get('reservation')}


def guest_identity(booking_id, traveler, property_id):
    subject = 'customer:' + traveler['customer_id'] if traveler.get('customer_id') else f'booking:{booking_id}:traveler:{traveler["id"]}'
    return 'travel-guest:' + groups.fingerprint({'property': property_id, 'subject': subject}), subject


async def link_guests(identity, plan_id, payload, session, sql):
    allocation_authority(session, sql)
    db = travel.database(session.tenant_db_name)
    async with inventory_lock(session.tenant_db_name, 'travel'):
        booking = await travel.find(db, 'travel_bookings', identity)
        plan = await db['travel_hotel_allocation_plans'].find_one({'_id': plan_id, 'booking_id': identity})
        if not plan:
            raise HTTPException(404, 'Allocation plan not found in this booking.')
        check_plan_property(session, sql, plan['property_id'])
        if plan['status'] != 'planned':
            raise HTTPException(409, 'Guest preparation requires a planned allocation.')
        parsed = AllocationQuote(**plan['input'])
        validate_rooming(booking, parsed)
        signature = groups.fingerprint({'plan': plan_id, 'revision': payload.expected_revision})
        replay = plan.get('last_guest_link_request_hash') == signature
        if not replay and payload.expected_revision != plan['revision']:
            raise HTTPException(409, 'Allocation plan changed. Reload before preparing guests.')
        hotel = await travel.find(db, 'hotels', plan['hotel_id'])
        binding = hotel.get('hotel_binding') or {}
        if not hotel.get('enabled', True) or binding.get('mode') != 'operated' or (binding.get('property_id') or 'business') != plan['property_id']:
            raise HTTPException(409, 'The hotel binding changed. Review the allocation first.')
        chosen = {traveler_id for ids in parsed.rooming.values() for traveler_id in ids}
        travelers = [row for row in booking['travelers'] if row['id'] in chosen]
        for traveler in travelers:
            if traveler.get('customer_id'):
                customer = await travel.find(db, 'travel_customers', traveler['customer_id'])
                if not customer.get('active', True):
                    raise HTTPException(409, 'A linked Travel customer is inactive. Review the traveller first.')
        links = {}
        now = datetime.now(UTC).isoformat()
        # Profile creation, explicit mappings, plan revision and audit commit together.
        # No email/login fields or identity-document claims are copied to Hotel profiles.
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                for traveler in travelers:
                    guest_id, subject = guest_identity(identity, traveler, plan['property_id'])
                    existing = await db['hotel_guests'].find_one({'_id': guest_id}, session=transaction)
                    if existing and (existing.get('_property_id') != plan['property_id'] or existing.get('travelIdentity') != subject):
                        raise HTTPException(409, 'Existing Hotel guest identity needs review; it was not replaced.')
                    if replay and not existing:
                        raise HTTPException(409, 'A prepared Hotel guest is missing. Review the linkage before retrying.')
                    if not existing:
                        await db['hotel_guests'].insert_one({'_id': guest_id, '_property_id': plan['property_id'],
                            'travelIdentity': subject, 'firstName': traveler['name'], 'lastName': '',
                            'phone': traveler.get('phone') or '', 'email': '', 'dob': traveler.get('date_of_birth'),
                            'profileStatus': 'draft', 'createdAt': now, 'updatedAt': now}, session=transaction)
                    links[traveler['id']] = guest_id
                if replay:
                    if plan.get('guest_links') != links:
                        raise HTTPException(409, 'Guest linkage changed. Reload this plan.')
                    return plan_view(plan, booking)
                updated = plan | {'guest_links': links, 'last_guest_link_request_hash': signature,
                    'revision': plan['revision'] + 1, 'updatedAt': now, 'updatedBy': session.user_id}
                await db['travel_hotel_allocation_plans'].replace_one({'_id': plan_id}, updated, session=transaction)
                await db['travel_hotel_allocation_revisions'].insert_one(updated | {'_id': f'{plan_id}:{updated["revision"]}'}, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.hotel_allocation.guests_prepared',
                    'recordId': plan_id, 'bookingId': identity, 'revision': updated['revision'],
                    'actorId': session.user_id, 'at': now}, session=transaction)
        return plan_view(updated, booking)


def check_plan_property(session, sql, property_id, finance=False):
    needed = {'hotel.reservations.manage'} | ({'hotel.finance.manage'} if finance else set())
    if not needed.issubset(set(session.permissions or [])):
        raise HTTPException(403, 'Your role cannot manage this allocation plan.')


async def list_plans(identity, session, sql):
    allocation_authority(session, sql)
    db = travel.database(session.tenant_db_name)
    booking = await travel.find(db, 'travel_bookings', identity)
    query = {'booking_id': identity}
    rows = await db['travel_hotel_allocation_plans'].find(query).limit(101).to_list(length=101)
    if len(rows) > 100:
        raise HTTPException(409, 'This booking exceeds the supported allocation plan limit.')
    return {'items': [plan_view(row, booking) for row in rows]}


def ensure_no_overlaps(plan, others):
    for other in others:
        for row in plan.group.allocations:
            ids = set(plan.rooming[row.key])
            for old in other['input']['group']['allocations']:
                if ids.intersection(other['input']['rooming'][old['key']]) and row.check_in < date.fromisoformat(old['check_out']) and date.fromisoformat(old['check_in']) < row.check_out:
                    raise HTTPException(409, 'A traveller already has an overlapping hotel allocation plan.')


async def save_plan(identity, payload, session, sql):
    allocation_authority(session, sql)
    db = travel.database(session.tenant_db_name)
    plan_id = groups.fingerprint({'booking': identity, 'request_key': payload.plan.group.request_key})
    signature = groups.fingerprint(payload.model_dump(mode='json'))
    # Same Travel lock as booking edits: the reviewed booking cannot change while saving.
    async with inventory_lock(session.tenant_db_name, 'travel'):
        booking = await travel.find(db, 'travel_bookings', identity)
        prior = await db['travel_hotel_allocation_plans'].find_one({'_id': plan_id})
        if prior:
            check_plan_property(session, sql, prior['property_id'],
                any(row.manual_adjustment for row in payload.plan.group.allocations))
            if prior.get('last_request_hash') == signature:
                return plan_view(prior, booking)
            if prior['status'] != 'planned':
                raise HTTPException(409, 'A reserved allocation must use its fulfilment workflow.')
        if payload.expected_revision != (prior or {}).get('revision', 0):
            raise HTTPException(409, 'Allocation plan changed. Reload it before saving.')
        estimate = await quote(identity, payload.plan, session, sql)
        if estimate['review_hash'] != payload.review_hash:
            raise HTTPException(409, 'Hotel cost or booking details changed. Calculate and review again.')
        if prior and prior['property_id'] != estimate['property_id']:
            raise HTTPException(422, 'Create a separate allocation plan for a different property.')
        others = await db['travel_hotel_allocation_plans'].find({'booking_id': identity, '_id': {'$ne': plan_id},
            'status': {'$ne': 'cancelled'}}).limit(101).to_list(length=101)
        if len(others) >= 100:
            raise HTTPException(409, 'This booking exceeds the supported allocation plan limit.')
        ensure_no_overlaps(payload.plan, others)
        now = datetime.now(UTC).isoformat()
        doc = {'_id': plan_id, 'id': plan_id, 'booking_id': identity, 'hotel_id': payload.plan.hotel_id,
            'property_id': estimate['property_id'], 'status': 'planned', 'revision': payload.expected_revision + 1,
            'input': payload.plan.model_dump(mode='json'), 'estimate': estimate, 'last_request_hash': signature,
            'createdAt': (prior or {}).get('createdAt', now), 'updatedAt': now, 'updatedBy': session.user_id}
        # Keep the reviewed revision and audit event together with the current projection.
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                await db['travel_hotel_allocation_plans'].replace_one({'_id': plan_id}, doc, upsert=True, session=transaction)
                await db['travel_hotel_allocation_revisions'].insert_one(doc | {'_id': f'{plan_id}:{doc["revision"]}'}, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.hotel_allocation.planned', 'recordId': plan_id,
                    'bookingId': identity, 'revision': doc['revision'], 'actorId': session.user_id, 'at': now}, session=transaction)
        return plan_view(doc, booking)


def validate_rooming(booking, payload):
    if booking.get('revision') != payload.booking_revision:
        raise HTTPException(409, 'Travel booking changed. Reload before quoting rooms.')
    if booking.get('status') not in {'draft', 'quoted'}:
        raise HTTPException(409, 'Room planning requires a draft or quoted Travel booking.')
    if not booking.get('departure_date') or not booking.get('return_date'):
        raise HTTPException(422, 'Set the trip departure and return dates first.')
    start, end = date.fromisoformat(booking['departure_date']), date.fromisoformat(booking['return_date'])
    travelers = {row['id']: row for row in booking.get('travelers', [])}
    allocations = payload.group.allocations
    if set(payload.rooming) != {row.key for row in allocations}:
        raise HTTPException(422, 'Provide a rooming list for every allocation.')
    seen = set()
    dates = set()
    for row in allocations:
        ids = payload.rooming[row.key]
        if not ids or len(set(ids)) != len(ids) or seen.intersection(ids) or not set(ids).issubset(travelers):
            raise HTTPException(422, 'Assign each selected trip traveller to exactly one room.')
        seen.update(ids)
        adults = sum(travelers[key]['age_group'] == 'adult' for key in ids)
        if any(travelers[key]['age_group'] == 'infant' for key in ids):
            raise HTTPException(422, 'Infant rooming requires a reviewed Hotel occupancy policy before quoting.')
        if row.adults != adults or row.children != len(ids) - adults:
            raise HTTPException(422, 'Room occupancy must match the selected travellers.')
        if row.customer_id or row.co_guests:
            raise HTTPException(422, 'Travel identities cannot be submitted as Hotel guest links.')
        if row.status == 'cancelled' or not start <= row.check_in < row.check_out <= end:
            raise HTTPException(422, 'Active room dates must fall within the trip dates.')
        dates.add((row.check_in, row.check_out))
        for stay in booking.get('supplier_stays', []):
            if stay['status'] not in {'cancelled', 'rejected'} and set(ids).intersection(stay['traveler_ids']) and row.check_in.isoformat() < stay['check_out'] and stay['check_in'] < row.check_out.isoformat():
                raise HTTPException(409, 'These travellers already have an overlapping supplier stay.')
    if len(dates) != 1:
        raise HTTPException(422, 'Quote one hotel stay interval per allocation plan.')
    if payload.group.revision != 0:
        raise HTTPException(422, 'Existing Hotel groups must be revised through their reservation workflow.')


async def quote(identity, payload, session, sql):
    allocation_authority(session, sql)
    needed = {'travel.bookings.manage', 'hotel.reservations.manage'}
    if any(row.manual_adjustment for row in payload.group.allocations):
        needed.add('hotel.finance.manage')
    if not needed.issubset(set(session.permissions or [])):
        raise HTTPException(403, 'Travel and Hotel reservation permissions are required; adjustments require finance permission.')
    db = travel.database(session.tenant_db_name)
    booking = await travel.find(db, 'travel_bookings', identity)
    validate_rooming(booking, payload)
    hotel = await travel.find(db, 'hotels', payload.hotel_id)
    binding = hotel.get('hotel_binding') or {}
    if not hotel.get('enabled', True) or binding.get('mode') != 'operated':
        raise HTTPException(422, 'Only an enabled operated hotel can quote PMS inventory. Partners require supplier confirmation.')
    property_id = binding.get('property_id') or 'business'
    async with inventory_lock(session.tenant_db_name):
        _, _, _, result = await groups.plan(session.tenant_db_name, payload.group, pricing_only=True)
    if result['currency'] != booking['currency']:
        raise HTTPException(422, 'Hotel and Travel booking currencies must match.')
    return {'booking_id': identity, 'booking_revision': booking['revision'], 'hotel_id': payload.hotel_id,
            'property_id': property_id, 'rooming': payload.rooming, 'quote': result,
            'inventory_held': False, 'guest_linkage_required': True, 'pricing_scope': 'hotel_room_and_selected_meals',
            'review_hash': groups.fingerprint({'booking': booking, 'hotel_binding': binding,
                'input': payload.model_dump(mode='json'), 'quote': result})}
