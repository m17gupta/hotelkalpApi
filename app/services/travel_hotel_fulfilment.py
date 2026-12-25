"""Reviewed Hotel reservations and Travel links commit in the same tenant transaction."""
from datetime import datetime, timedelta, UTC
from uuid import uuid4
from fastapi import HTTPException
from pydantic import Field
from app.services import travel_lifecycle as travel, travel_hotel_allocations as allocations
from app.services.kalp_hotel import reservation_groups as groups
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.schemas.kalp_hotel.reservation_groups import ReservationGroupInput


class Reserve(allocations.PlanRevision):
    quote_id: str = Field(min_length=1, max_length=80)
    review_hash: str = Field(pattern=r'^[a-f0-9]{64}$')


async def load_plan(identity, plan_id, session, sql):
    allocations.allocation_authority(session, sql)
    db = travel.database(session.tenant_db_name)
    booking = await travel.find(db, 'travel_bookings', identity)
    plan = await db['travel_hotel_allocation_plans'].find_one({'_id': plan_id, 'booking_id': identity})
    if not plan:
        raise HTTPException(404, 'Allocation plan not found in this booking.')
    allocations.check_plan_property(session, sql, plan['property_id'],
        any(float(row.get('manual_adjustment') or 0) for row in plan['input']['group']['allocations']))
    return db, booking, plan


async def reservation_input(db, booking, plan):
    if plan['status'] != 'planned':
        raise HTTPException(409, 'This allocation is no longer awaiting reservation.')
    parsed = allocations.AllocationQuote(**plan['input'])
    allocations.validate_rooming(booking, parsed)
    hotel = await travel.find(db, 'hotels', plan['hotel_id'])
    binding = hotel.get('hotel_binding') or {}
    if not hotel.get('enabled', True) or binding.get('mode') != 'operated' or (binding.get('property_id') or 'business') != plan['property_id']:
        raise HTTPException(409, 'The operated hotel binding changed. Review the plan.')
    travelers = {row['id']: row for row in booking['travelers']}
    selected = {key for keys in parsed.rooming.values() for key in keys}
    if set(plan.get('guest_links', {})) != selected:
        raise HTTPException(409, 'Prepare Hotel guest profiles for this saved rooming plan first.')
    for key in selected:
        guest_id, subject = allocations.guest_identity(str(booking['_id']), travelers[key], plan['property_id'])
        profile = await db['hotel_guests'].find_one({'_id': guest_id, '_property_id': plan['property_id'], 'travelIdentity': subject})
        if not profile or plan['guest_links'][key] != guest_id:
            raise HTTPException(409, 'A prepared Hotel guest is missing or changed. Review the linkage.')
    value = parsed.group.model_dump(mode='json')
    value['request_key'] = 'travel-' + plan['id']
    value['quote_hash'] = None
    for room in value['allocations']:
        ids = parsed.rooming[room['key']]
        primary = next((key for key in ids if travelers[key]['age_group'] == 'adult'), None)
        if not primary:
            raise HTTPException(422, 'Every room requires an adult guest.')
        room['customer_id'] = plan['guest_links'][primary]
        room['co_guests'] = [{'customerId': plan['guest_links'][key], 'kind': travelers[key]['age_group']} for key in ids if key != primary]
        room['status'] = 'confirmed'
    return ReservationGroupInput(**value), None


async def create_quote(identity, plan_id, payload, session, sql):
    async with inventory_lock(session.tenant_db_name, 'travel'):
        db, booking, plan = await load_plan(identity, plan_id, session, sql)
        if plan['revision'] != payload.expected_revision:
            raise HTTPException(409, 'Plan changed. Reload before quoting a reservation.')
        group_input, scope = await reservation_input(db, booking, plan)
        async with inventory_lock(session.tenant_db_name):
            _, _, _, quote = await groups.plan(session.tenant_db_name, group_input)
        if quote['currency'] != booking['currency']:
            raise HTTPException(409, 'Hotel and Travel currencies differ.')
        now = datetime.now(UTC)
        doc = {'_id': str(uuid4()), 'booking_id': identity, 'plan_id': plan_id,
            'plan_revision': plan['revision'], 'booking_revision': booking['revision'], 'property_id': plan['property_id'],
            'group_input': group_input.model_dump(mode='json'), 'quote': quote,
            'createdAt': now.isoformat(), 'expiresAt': (now + timedelta(minutes=10)).isoformat()}
        doc['review_hash'] = groups.fingerprint(doc)
        await db['travel_hotel_reservation_quotes'].insert_one(doc)
        return {'quote_id': doc['_id'], 'review_hash': doc['review_hash'], 'quote': quote,
                'expires_at': doc['expiresAt'], 'plan_revision': plan['revision'], 'inventory_held': False}


async def reserve(identity, plan_id, payload, session, sql):
    async with inventory_lock(session.tenant_db_name, 'travel'):
        db, booking, plan = await load_plan(identity, plan_id, session, sql)
        quoted = await db['travel_hotel_reservation_quotes'].find_one({'_id': payload.quote_id,
            'booking_id': identity, 'plan_id': plan_id, 'property_id': plan['property_id']})
        if not quoted or quoted['review_hash'] != payload.review_hash:
            raise HTTPException(409, 'Review a reservation quote for this allocation first.')
        if plan['status'] == 'reserved' and plan.get('reservation_quote_id') == payload.quote_id:
            return allocations.plan_view(plan, booking)
        if plan['revision'] != payload.expected_revision or quoted['plan_revision'] != plan['revision'] or quoted['booking_revision'] != booking['revision']:
            raise HTTPException(409, 'Booking or plan changed. Obtain a fresh reservation quote.')
        if datetime.now(UTC) >= datetime.fromisoformat(quoted['expiresAt']):
            raise HTTPException(409, 'Reservation quote expired. Calculate again.')
        group_input, scope = await reservation_input(db, booking, plan)
        if group_input.model_dump(mode='json') != quoted['group_input']:
            raise HTTPException(409, 'Guest or rooming details changed. Calculate again.')
        group_input.quote_hash = quoted['quote']['hash']
        now = datetime.now(UTC).isoformat()
        updated = None
        async def linked(group, transaction):
            nonlocal updated
            group['travelBookingId'], group['travelAllocationPlanId'] = identity, plan_id
            await groups.database(session.tenant_db_name)['hotel_reservation_groups'].update_one({'_id': group['id']},
                {'$set': {'travelBookingId': identity, 'travelAllocationPlanId': plan_id}}, session=transaction)
            updated = plan | {'status': 'reserved', 'revision': plan['revision'] + 1,
                'reservation_quote_id': payload.quote_id, 'updatedAt': now, 'updatedBy': session.user_id,
                'reservation': {'group_id': group['id'], 'booking_ids': group['bookingIds'],
                    'currency': group['currency'], 'total': group['total'], 'reservedAt': now}}
            await db['travel_hotel_allocation_plans'].replace_one({'_id': plan_id}, updated, session=transaction)
            await db['travel_hotel_allocation_revisions'].insert_one(updated | {'_id': f'{plan_id}:{updated["revision"]}'}, session=transaction)
            await db['audit_events'].insert_one({'action': 'travel.hotel_allocation.reserved', 'recordId': plan_id,
                'bookingId': identity, 'groupId': group['id'], 'revision': updated['revision'], 'actorId': session.user_id, 'at': now}, session=transaction)
        await groups.save(session.tenant_db_name, group_input, session.user_id, on_saved=linked)
        if updated is None:
            raise HTTPException(409, 'An existing Hotel group needs linkage review; no new reservation was created.')
        return allocations.plan_view(updated, booking)
