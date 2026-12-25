"""Reviewed cancellation releases linked Hotel inventory in one tenant transaction."""
from contextlib import AsyncExitStack
from datetime import datetime, UTC
from fastapi import HTTPException
from pydantic import Field
from app.services import travel_lifecycle as travel, travel_hotel_allocations as allocations
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.reservation_groups import fingerprint


class Cancel(travel.Strict):
    review_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')
    reason: str = Field(min_length=3, max_length=1000)
    acknowledge_finance_review: bool = False


async def load(identity, session, sql, transaction=None):
    if 'travel.bookings.manage' not in set(session.permissions or []):
        raise HTTPException(403, 'Travel booking management is required.')
    db = travel.database(session.tenant_db_name)
    args = {'session': transaction} if transaction else {}
    booking = await db['travel_bookings'].find_one({'_id': identity}, **args)
    if not booking: raise HTTPException(404, 'Trip booking not found.')
    plans = await db['travel_hotel_allocation_plans'].find({'booking_id': identity}, **args).limit(101).to_list(length=101)
    if len(plans) > 100: raise HTTPException(409, 'This trip needs a larger cancellation review.')
    groups, children, properties = [], [], {}
    if plans: allocations.allocation_authority(session, sql)
    for plan in plans:
        property_id = plan['property_id']
        allocations.check_plan_property(session, sql, property_id)
        hotel = await db['hotels'].find_one({'_id': plan['hotel_id']}, **args)
        properties[property_id] = {'name': (hotel or {}).get('name') or 'Hotel business'}
        reservation = plan.get('reservation')
        if plan['status'] == 'reserved' and not reservation:
            raise HTTPException(409, 'A reserved allocation has no Hotel linkage. Reconcile it first.')
        if not reservation: continue
        group = await db['hotel_reservation_groups'].find_one({'_id': reservation['group_id'],
            'travelBookingId': identity, 'travelAllocationPlanId': plan['id']}, **args)
        if not group or set(group['bookingIds']) != set(reservation['booking_ids']):
            raise HTTPException(409, 'A linked Hotel group changed. Reconcile it before cancellation.')
        groups.append(group)
        rows = await db['bookings'].find({'_id': {'$in': group['bookingIds']},
            'groupId': group['id']}, **args).limit(31).to_list(length=31)
        if len(rows) != len(group['bookingIds']) or len(rows) > 30:
            raise HTTPException(409, 'Linked Hotel room history is incomplete.')
        children.extend(rows)
    invoices = await db['travel_invoices'].find({'bookingId': identity, 'status': 'issued'}, **args).limit(2).to_list(length=2)
    hotel_invoices = await db['hotel_invoices'].find({'status': 'issued', '$or': [
        {'_id': {'$in': [str(row['_id']) for row in children]}},
        {'bookingId': {'$in': [str(row['_id']) for row in children]}},
        {'groupId': {'$in': [row['id'] for row in groups]}}]}, **args).limit(301).to_list(length=301) if groups else []
    if len(invoices) > 1 or len(hotel_invoices) > 300:
        raise HTTPException(409, 'Invoice history needs reconciliation before cancellation.')
    return db, {'booking': booking, 'plans': plans, 'groups': groups, 'children': children,
        'properties': properties, 'invoices': invoices, 'hotel_invoices': hotel_invoices}


def validate(state, permissions):
    booking = state['booking']
    if any(row['status'] not in {'cancelled', 'rejected'} for row in booking.get('supplier_stays', [])):
        raise HTTPException(409, 'Record supplier cancellation or rejection before approving this trip cancellation.')
    if booking['status'] not in {'draft', 'quoted', 'confirmed'}:
        raise HTTPException(409, 'Only a draft, quoted or confirmed trip can use this cancellation flow.')
    if (booking.get('customerCancellation') or {}).get('status') == 'declined':
        raise HTTPException(409, 'Reopen the declined customer request before approving cancellation.')
    if any(plan['status'] not in {'planned', 'reserved'} for plan in state['plans']):
        raise HTTPException(409, 'An allocation already changed. Reconcile this trip first.')
    if any(row.get('status') not in {'pending', 'confirmed'} for row in state['children']):
        raise HTTPException(409, 'A room is checked in, completed or already cancelled. Use its operational reconciliation workflow.')
    if state['invoices'] and 'travel.finance.manage' not in set(permissions or []):
        raise HTTPException(403, 'Travel finance management is required for an issued trip invoice.')
    if state['hotel_invoices'] and 'hotel.finance.manage' not in set(permissions or []):
        raise HTTPException(403, 'Hotel finance management is required for issued Hotel invoices.')


def summary(state):
    return {'bookingId': str(state['booking']['_id']), 'title': state['booking']['title'],
        'review_hash': fingerprint(state), 'room_count': len(state['children']),
        'plans': [{'hotel_id': plan['hotel_id'], 'property_id': plan['property_id'],
            'property_name': state['properties'][plan['property_id']].get('name') or 'Hotel business',
            'status': plan['status'], 'room_count': len((plan.get('reservation') or {}).get('booking_ids', []))}
            for plan in state['plans']],
        'issued_invoice_count': len(state['invoices']) + len(state['hotel_invoices']),
        'finance_review_required': bool(state['invoices'] or state['hotel_invoices'])}


async def preview(identity, session, sql):
    _, state = await load(identity, session, sql)
    if state['booking'].get('cancellationExecution'):
        return {'completed': True, 'result': state['booking']['cancellationExecution']['result']}
    validate(state, session.permissions)
    return summary(state)


async def cancel(identity, payload, session, sql):
    name = session.tenant_db_name
    async with inventory_lock(name, 'travel'):
        db, initial = await load(identity, session, sql)
        signature = fingerprint(payload.model_dump(mode='json'))
        completed = initial['booking'].get('cancellationExecution')
        if completed:
            if completed['signature'] == signature: return completed['result']
            raise HTTPException(409, 'This cancellation was already completed with a different request.')
        async with AsyncExitStack() as locks:
            if initial['plans']:
                await locks.enter_async_context(inventory_lock(name))
            async with await db.client.start_session() as transaction:
                async with transaction.start_transaction():
                    _, state = await load(identity, session, sql, transaction)
                    validate(state, session.permissions)
                    if payload.review_hash != fingerprint(state):
                        raise HTTPException(409, 'Cancellation details changed. Review the affected rooms and invoices again.')
                    financial = bool(state['invoices'] or state['hotel_invoices'])
                    if financial and not payload.acknowledge_finance_review:
                        raise HTTPException(422, 'Acknowledge separate invoice correction and refund review. Cancellation does not change invoices or move funds.')
                    for plan in state['plans']:
                        if state['hotel_invoices']:
                            allocations.check_plan_property(session, sql, plan['property_id'], finance=True)
                    now = datetime.now(UTC).isoformat()
                    result = {'bookingId': identity, 'status': 'cancelled', 'released_rooms': len(state['children']),
                        'cancelled_plans': len(state['plans']), 'finance_review_required': financial,
                        'cancelledAt': now, 'reason': payload.reason, 'funds_moved': False}
                    for child in state['children']:
                        await db['bookings'].update_one({'_id': child['_id'], 'groupId': child['groupId']},
                            {'$set': {'status': 'cancelled', 'updatedAt': now, 'travelCancellation': result}}, session=transaction)
                    for group in state['groups']:
                        await db['hotel_reservation_groups'].update_one({'_id': group['_id'], 'travelBookingId': identity},
                            {'$set': {'status': 'cancelled', 'updatedAt': now, 'updatedBy': session.user_id,
                                'travelCancellation': result}, '$inc': {'revision': 1}}, session=transaction)
                    for plan in state['plans']:
                        updated = plan | {'status': 'cancelled', 'revision': plan['revision'] + 1,
                            'updatedAt': now, 'updatedBy': session.user_id, 'cancellation': result}
                        await db['travel_hotel_allocation_plans'].replace_one({'_id': plan['_id']}, updated, session=transaction)
                        await db['travel_hotel_allocation_revisions'].insert_one(updated | {'_id': f'{plan["id"]}:{updated["revision"]}'}, session=transaction)
                    request = (state['booking'].get('customerCancellation') or {'requestedAt': now, 'reason': payload.reason}) | {
                        'status': 'approved', 'reviewReason': payload.reason, 'reviewedAt': now,
                        'reviewedBy': session.user_id, 'financeReviewRequired': financial}
                    await db['travel_bookings'].update_one({'_id': identity}, {'$set': {'status': 'cancelled',
                        'customerCancellation': request, 'updatedAt': now, 'updatedBy': session.user_id,
                        'cancellationExecution': {'signature': signature, 'result': result}}, '$inc': {'revision': 1}}, session=transaction)
                    await db['audit_events'].insert_one({'action': 'travel.cancellation.approved', 'bookingId': identity,
                        'actorId': session.user_id, 'result': result, 'at': now}, session=transaction)
        return result
