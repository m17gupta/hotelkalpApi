"""Customer cancellation intake and staff triage; no inventory or finance mutations."""
from datetime import datetime, UTC
from typing import Literal
from fastapi import HTTPException
from pydantic import Field
from app.services import travel_lifecycle as travel
from app.services.kalp_hotel.inventory_lock import inventory_lock


class Request(travel.Strict):
    reason: str = Field(min_length=3, max_length=1000)


class Review(travel.Strict):
    decision: Literal['under_review', 'declined']
    reason: str = Field(min_length=3, max_length=1000)
    expected_requested_at: str = Field(min_length=10, max_length=80)
    expected_reviewed_at: str | None = Field(default=None, max_length=80)


def public_request(booking):
    value = booking.get('customerCancellation')
    return {key: value.get(key) for key in
        ('status', 'reason', 'requestedAt', 'reviewReason', 'reviewedAt', 'financeReviewRequired')} if value else None


async def request(name, booking_id, customer_id, payload):
    db = travel.database(name)
    async with inventory_lock(name, 'travel'):
        booking = await db['travel_bookings'].find_one({'_id': booking_id, 'portalCustomerId': customer_id})
        if not booking:
            raise HTTPException(404, 'Trip booking not found.')
        if booking.get('customerCancellation'):
            return public_request(booking)
        if booking['status'] not in {'draft', 'quoted', 'confirmed'}:
            raise HTTPException(409, 'Contact the team about this trip status.')
        value = {'status': 'requested', 'reason': payload.reason, 'requestedAt': datetime.now(UTC).isoformat()}
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                await db['travel_bookings'].update_one({'_id': booking_id, 'portalCustomerId': customer_id},
                    {'$set': {'customerCancellation': value}}, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.cancellation.requested',
                    'bookingId': booking_id, 'actorId': customer_id, 'at': value['requestedAt']}, session=transaction)
        return public_request({'customerCancellation': value})


async def review(name, booking_id, payload, actor):
    db = travel.database(name)
    async with inventory_lock(name, 'travel'):
        booking = await travel.find(db, 'travel_bookings', booking_id)
        value = booking.get('customerCancellation')
        if not value or value['requestedAt'] != payload.expected_requested_at:
            raise HTTPException(409, 'Cancellation request changed. Reload before reviewing.')
        if value['status'] == payload.decision and value.get('reviewReason') == payload.reason:
            return public_request(booking)
        if value.get('reviewedAt') != payload.expected_reviewed_at:
            raise HTTPException(409, 'Another staff member reviewed this request. Reload before changing it.')
        if value['status'] not in {'requested', 'under_review'}:
            raise HTTPException(409, 'This request is already resolved.')
        if booking['status'] not in {'draft', 'quoted', 'confirmed'}:
            raise HTTPException(409, 'Trip status changed. Review its current lifecycle first.')
        updated = value | {'status': payload.decision, 'reviewReason': payload.reason,
            'reviewedAt': datetime.now(UTC).isoformat(), 'reviewedBy': actor}
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                await db['travel_bookings'].update_one({'_id': booking_id},
                    {'$set': {'customerCancellation': updated}}, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.cancellation.' + payload.decision,
                    'bookingId': booking_id, 'actorId': actor, 'at': updated['reviewedAt']}, session=transaction)
        return public_request({'customerCancellation': updated})
