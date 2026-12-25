"""Manual partner fulfilment evidence; never books supplier inventory or sends messages."""
from datetime import date, datetime, UTC
from typing import Literal
from fastapi import HTTPException
from pydantic import Field, model_validator
from app.services import travel_lifecycle as travel
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.reservation_groups import fingerprint

TERMINAL = {'cancelled', 'rejected'}
TRANSITIONS = {'requested': {'confirmed', 'rejected', 'cancellation_requested'},
               'confirmed': {'cancellation_requested'}, 'cancellation_requested': {'cancelled'}}


class RequestStay(travel.Strict):
    booking_revision: int = Field(ge=1)
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')
    hotel_id: str = Field(min_length=1, max_length=120)
    check_in: date
    check_out: date
    room_description: str = Field(min_length=3, max_length=300)
    room_count: int = Field(ge=1, le=30, strict=True)
    traveler_ids: list[str] = Field(min_length=1, max_length=200)
    evidence: str = Field(min_length=3, max_length=1000)

    @model_validator(mode='after')
    def dates_and_roster(self):
        if self.check_out <= self.check_in: raise ValueError('Check-out must follow check-in.')
        if len(self.traveler_ids) != len(set(self.traveler_ids)): raise ValueError('Do not repeat travellers.')
        if not self.room_description.strip() or not self.evidence.strip(): raise ValueError('Describe the stay and evidence.')
        return self


class UpdateStay(travel.Strict):
    expected_revision: int = Field(ge=1)
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')
    status: Literal['confirmed', 'rejected', 'cancellation_requested', 'cancelled']
    reference: str = Field(min_length=3, max_length=160)
    evidence: str = Field(min_length=3, max_length=1000)

    @model_validator(mode='after')
    def nonblank(self):
        if not self.reference.strip() or not self.evidence.strip(): raise ValueError('Provide the supplier reference and evidence.')
        return self


def public(row):
    return {key: value for key, value in row.items() if key not in {'request_hash', 'request_key'}}


def customer_stays(booking):
    return [{key: row[key] for key in ('hotel_name', 'check_in', 'check_out', 'room_description', 'room_count', 'status')}
            | {'travelers_count': len(row['traveler_ids']), 'fulfilment': 'supplier_record'}
            for row in booking.get('supplier_stays', [])]


def guard_booking_change(prior, proposed):
    active = [row for row in prior.get('supplier_stays', []) if row['status'] not in TERMINAL]
    if active and any(prior.get(key) != proposed.get(key) for key in
                      ('customer_id', 'departure_date', 'return_date', 'travelers', 'currency')):
        raise HTTPException(409, 'Reconcile supplier stays before changing travellers, dates, payer or currency.')
    if active and proposed['status'] == 'cancelled':
        raise HTTPException(409, 'Record supplier cancellation or rejection before cancelling this trip.')
    if proposed['status'] in {'confirmed', 'in_progress', 'completed'} and any(row['status'] != 'confirmed' for row in active):
        raise HTTPException(409, 'Every active supplier stay needs confirmation before this trip can advance.')


def validate_request(booking, hotel, payload):
    if booking['status'] not in {'draft', 'quoted'}:
        raise HTTPException(409, 'Add supplier stays while the trip is draft or quoted.')
    if booking['revision'] != payload.booking_revision:
        raise HTTPException(409, 'Booking changed. Reload the saved traveller list first.')
    if not hotel.get('enabled', True) or (hotel.get('hotel_binding') or {}).get('mode') != 'partner':
        raise HTTPException(422, 'Choose an enabled partner hotel; operated and catalogue-only hotels use separate flows.')
    if not booking.get('departure_date') or not booking.get('return_date') or not (
        date.fromisoformat(booking['departure_date']) <= payload.check_in < payload.check_out <= date.fromisoformat(booking['return_date'])):
        raise HTTPException(422, 'Supplier stay dates must fall within the saved trip dates.')
    if not set(payload.traveler_ids).issubset({row['id'] for row in booking['travelers']}):
        raise HTTPException(422, 'Select travellers from this booking only.')
    for row in booking.get('supplier_stays', []):
        if row['status'] not in TERMINAL and set(row['traveler_ids']) & set(payload.traveler_ids) and (
            row['check_in'] < payload.check_out.isoformat() and payload.check_in.isoformat() < row['check_out']):
            raise HTTPException(409, 'These travellers already have an overlapping supplier stay.')


async def read(name, booking_id):
    db = travel.database(name)
    booking = await travel.find(db, 'travel_bookings', booking_id)
    hotels = await db['hotels'].find({'enabled': {'$ne': False}, 'hotel_binding.mode': 'partner'},
                                    {'name': 1, 'hotelName': 1}).limit(1001).to_list(length=1001)
    if len(hotels) > 1000: raise HTTPException(409, 'Narrow the supplier catalogue first.')
    return {'booking_revision': booking['revision'], 'items': [public(row) for row in booking.get('supplier_stays', [])],
            'hotels': [{'id': str(row['_id']), 'name': row.get('name') or row.get('hotelName') or 'Partner hotel'} for row in hotels]}


async def change(name, booking_id, payload, actor, stay_id=None):
    db = travel.database(name)
    signature = fingerprint(payload.model_dump(mode='json'))
    async with inventory_lock(name, 'travel'):
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                booking = await db['travel_bookings'].find_one({'_id': booking_id}, session=transaction)
                if not booking: raise HTTPException(404, 'Trip booking not found.')
                rows = booking.get('supplier_stays', [])
                now = datetime.now(UTC).isoformat()
                if stay_id is None:
                    stay_id = fingerprint({'booking': booking_id, 'request': payload.request_key})
                    prior = next((row for row in rows if row['id'] == stay_id), None)
                    if prior:
                        if prior['request_hash'] != signature: raise HTTPException(409, 'This request key already records different stay details.')
                        return public(prior)
                    if len(rows) >= 30: raise HTTPException(409, 'This booking has reached its supplier stay limit.')
                    from bson import ObjectId
                    key = ObjectId(payload.hotel_id) if ObjectId.is_valid(payload.hotel_id) else payload.hotel_id
                    hotel = await db['hotels'].find_one({'_id': key}, session=transaction)
                    if not hotel: raise HTTPException(404, 'Partner hotel not found in this business.')
                    validate_request(booking, hotel, payload)
                    # Do not overlap a supplier request with any active operated room plan.
                    plans = await db['travel_hotel_allocation_plans'].find({'booking_id': booking_id,
                        'status': {'$in': ['planned', 'reserved']}}, session=transaction).limit(101).to_list(length=101)
                    if len(plans) > 100: raise HTTPException(409, 'Review this booking allocation history first.')
                    for plan in plans:
                        group = plan['input']['group']
                        for allocation in group['allocations']:
                            guests = set(plan['input']['rooming'][allocation['key']])
                            if guests & set(payload.traveler_ids) and allocation['check_in'] < payload.check_out.isoformat() and payload.check_in.isoformat() < allocation['check_out']:
                                raise HTTPException(409, 'These travellers already have an overlapping operated Hotel plan.')
                    row = payload.model_dump(mode='json') | {'id': stay_id, 'hotel_name': hotel.get('name') or hotel.get('hotelName') or 'Partner hotel',
                        'status': 'requested', 'revision': 1, 'request_hash': signature, 'createdAt': now, 'updatedAt': now,
                        'history': [{'status': 'requested', 'evidence': payload.evidence, 'reference': '', 'actor': actor, 'at': now}]}
                    rows = rows + [row]
                else:
                    row = next((row for row in rows if row['id'] == stay_id), None)
                    if not row: raise HTTPException(404, 'Supplier stay not found in this booking.')
                    replay = next((event for event in row['history'] if event.get('request_key') == payload.request_key), None)
                    if replay:
                        if replay['request_hash'] != signature: raise HTTPException(409, 'This action key already records different evidence.')
                        return public(row)
                    if booking['status'] in {'cancelled', 'completed', 'in_progress'}:
                        raise HTTPException(409, 'This trip requires operational reconciliation before supplier changes.')
                    if row['revision'] != payload.expected_revision: raise HTTPException(409, 'Supplier record changed. Reload before recording evidence.')
                    if payload.status not in TRANSITIONS.get(row['status'], set()): raise HTTPException(409, 'Unsupported supplier status transition.')
                    row = row | {'status': payload.status, 'revision': row['revision'] + 1, 'updatedAt': now,
                        'history': row['history'] + [payload.model_dump() | {'actor': actor, 'at': now, 'request_hash': signature}]}
                    rows = [row if item['id'] == stay_id else item for item in rows]
                await db['travel_bookings'].update_one({'_id': booking_id}, {'$set': {'supplier_stays': rows}}, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.supplier_stay.' + row['status'], 'entityId': stay_id,
                    'bookingId': booking_id, 'actorUserId': actor, 'createdAt': now}, session=transaction)
                return public(row)
