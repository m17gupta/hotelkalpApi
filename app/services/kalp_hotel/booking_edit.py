"""Reviewable, property-scoped booking edits using the canonical stay quote."""
import json
from datetime import datetime, UTC
from decimal import Decimal
from hashlib import sha256

from fastapi import HTTPException
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database, property_identity
from app.repositories.kalp_hotel import bookings, rooms, room_types, pricing, meal_plans
from app.repositories.kalp_hotel.booking_sources import validate_selection
from app.services.kalp_hotel import base_quote
from app.services.kalp_hotel.booking_guests import validate_guests
from app.services.kalp_hotel.booking_times import normalize_times
from app.services.kalp_hotel.inventory_calendar import ensure_booking_available, operational
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.room_attributes import ensure_capacity


def room_number(data):
    value = data.get('room_number', data.get('roomNumber'))
    return '' if value is None or str(value).strip().lower() in {'', 'null', 'none'} else str(value).strip()


def pending_without_room(data):
    """Do not rewrite historical closed or cancelled stays."""
    result = dict(data)
    if not room_number(result) and str(result.get('status', 'pending')).lower() in {'pending', 'confirmed'}:
        result['status'] = 'pending'
    return result


async def editable(db_name, booking_id):
    current = await bookings.get_by_id(db_name, booking_id)
    if not current:
        raise HTTPException(404, 'Booking not found in this hotel.')
    if not operational(current.model_dump()):
        raise HTTPException(409, 'Sample bookings cannot be edited through the live booking workflow.')
    if current.group_id:
        raise HTTPException(409, 'Edit this room through its group reservation so the shared charges remain together.')
    if current.status.lower().replace('_', '-') not in {'pending', 'confirmed'}:
        raise HTTPException(409, 'Only pending or confirmed stays can change booking details here.')
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    claim = await db['hotel_invoice_claims'].find_one({'_id': booking_id})
    issued = await db['hotel_invoices'].find_one({'status': 'issued', '$or': [
        {'_id': (claim or {}).get('invoiceId', booking_id)}, {'bookingId': booking_id}, {'bookingIds': booking_id},
    ]})
    if issued:
        raise HTTPException(409, 'This booking has an issued invoice. Reconcile the invoice before changing its stay or charges.')
    return current


async def options(db_name, booking_id):
    current = await editable(db_name, booking_id)
    kinds = {str(kind.id): kind for kind in await room_types.list_all(db_name)}
    result = []
    for room in await rooms.list_all(db_name):
        kind = kinds.get(room.room_type_id)
        if not kind or not operational(kind.model_dump()) or not operational(room.model_dump()) or not room.is_active:
            continue
        if not room_number(room.model_dump()) or room.status.lower().replace('_', '-') in {'maintenance', 'out-of-order', 'blocked', 'out-of-service'}:
            continue
        result.append({'id': str(room.id), 'number': str(room.room_number), 'typeId': str(kind.id),
                       'typeName': kind.name, 'capacity': room.max_occupancy_override or kind.max_occupancy,
                       'floor': str(room.floor), 'readiness': room.readiness})
    result.sort(key=lambda row: (row['typeId'] != current.room_type_id, row['number']))
    return {'items': result, 'currentRoomId': next((r['id'] for r in result if r['number'] == room_number(current.model_dump()) and r['typeId'] == current.room_type_id), None),
            'registeredGuest': bool(current.customer_id), 'availabilityCheckedOnReview': True}


async def plan(db_name, booking_id, payload):
    current = await editable(db_name, booking_id)
    original = current.model_dump()
    patch = payload.model_dump(mode='json', exclude={'expected_source_hash', 'nightly_rate_override', 'rate_override_reason', 'clear_rate_override'}, exclude_unset=True, exclude_none=True)
    previous = current.base_quote or {}
    override = previous.get('rateOverride')
    rate_changed = payload.nightly_rate_override is not None or payload.clear_rate_override
    if payload.clear_rate_override:
        override = None
    elif payload.nightly_rate_override is not None:
        override = {'nightlyRate': float(payload.nightly_rate_override), 'reason': payload.rate_override_reason}
    selected = patch.pop('room_id', None)
    if selected:
        room = await rooms.get_by_id(db_name, selected)
        if not room or not operational(room.model_dump()) or not room.is_active or not room_number(room.model_dump()):
            raise HTTPException(422, 'Choose a registered room in this hotel.')
        kind = await room_types.get_by_id(db_name, room.room_type_id)
        if not kind or not operational(kind.model_dump()):
            raise HTTPException(422, 'Choose an operational room type.')
        patch |= {'room_number': str(room.room_number), 'room_type_id': str(kind.id), 'room_type_name': kind.name}
    merged = original | patch
    if current.customer_id and 'guest_name' in patch and patch['guest_name'] != current.guest_name:
        raise HTTPException(422, 'Change the registered lead guest through Guest registration.')
    merged = pending_without_room(merged)
    if room_number(merged) and not room_number(original):
        merged['status'] = 'confirmed'
    merged = await validate_selection(db_name, merged, original)
    merged = await normalize_times(db_name, merged)
    if any(merged.get(k) != original.get(k) for k in ('adults', 'children', 'room_type_id')):
        merged = await validate_guests(db_name, merged)
    await ensure_capacity(db_name, merged)
    await ensure_booking_available(db_name, merged, booking_id)
    price_changed = rate_changed or any(merged.get(k) != original.get(k) for k in ('check_in', 'check_out', 'room_number', 'room_type_id', 'adults', 'children', 'meal_plan_id', 'meal_quantity'))
    quote = None
    if price_changed:
        source = 'room_type'
        if room_number(merged) and not override:
            matches = [r for r in await rooms.list_all(db_name) if str(r.room_number) == room_number(merged) and r.room_type_id == merged['room_type_id'] and operational(r.model_dump()) and r.is_active]
            if len(matches) != 1:
                raise HTTPException(422, 'Choose a unique registered room in this hotel.')
            rates = [r for r in await pricing.list_all(db_name) if r.room_id == str(matches[0].id) and operational(r.model_dump())]
            if len(rates) > 1:
                raise HTTPException(409, 'This room has multiple rates. Resolve Room rates before reviewing.')
            if rates:
                source = 'room_rate'
        quote = await base_quote.quote(db_name, merged | {'_coupon_booking_id': booking_id, 'quote_source': source,
            '_booking_rate_override': override,
            'manual_adjustment': previous.get('manualAdjustment', 0), 'manual_adjustment_reason': previous.get('adjustmentReason', '')})
        if previous.get('rateOverrideHistory'):
            quote['rateOverrideHistory'] = previous['rateOverrideHistory']
        if quote['currency'] != current.currency:
            raise HTTPException(409, 'Room currency differs from this booking. Currency conversion is not automatic.')
        meal = Decimal(str(current.total_meal_cost))
        if not meal.is_finite() or meal < 0:
            raise HTTPException(409, 'Reconcile the recorded meal charges before editing this stay.')
        if merged.get('meal_plan_id') or merged.get('meal_quantity') is not None:
            meal = Decimal(str(quote['mealTotal']))
        merged |= {'total_room_cost': quote['roomTotal'], 'grand_total': float(Decimal(str(quote['roomTotal'])) + meal),
                   'total_meal_cost': float(meal), 'nights': quote['nights'], 'base_quote': quote}
    changes = {key: value for key, value in merged.items() if value != original.get(key)}
    # Legacy rows may not have timestamps; model defaults must not make every review stale.
    source = {key: value for key, value in original.items() if key not in {'created_at', 'updated_at'}}
    digest = sha256(json.dumps({'property': property_identity(db_name), 'booking': source, 'changes': changes, 'quote': quote},
                               sort_keys=True, default=str).encode()).hexdigest()
    return {'sourceHash': digest, 'bookingId': booking_id, 'roomNumber': room_number(merged) or None,
            'roomTypeName': merged['room_type_name'], 'status': merged['status'], 'currency': current.currency,
            'guestName': merged['guest_name'], 'checkIn': merged['check_in'], 'checkOut': merged['check_out'],
            'bookingSource': merged.get('booking_source'), 'sourceReference': merged.get('booking_source_detail'),
            'adults': merged['adults'], 'children': merged['children'], 'specialRequests': merged.get('special_requests'),
            'nights': merged['nights'], 'roomTotal': merged['total_room_cost'], 'mealTotal': merged['total_meal_cost'],
            'total': merged['grand_total'], 'previousTotal': current.grand_total, 'quote': quote}, changes


async def save(db_name, booking_id, payload, actor_id=None):
    async with inventory_lock(db_name):
        review, changes = await plan(db_name, booking_id, payload)
        if not payload.expected_source_hash or payload.expected_source_hash != review['sourceHash']:
            raise HTTPException(409, 'Booking, availability or rates changed. Reload the booking and review again.')
        if payload.nightly_rate_override is not None or payload.clear_rate_override:
            if not actor_id:
                raise HTTPException(403, 'An authenticated finance operator is required for a booking rate change.')
            quote = changes.setdefault('base_quote', review['quote'])
            quote['rateOverrideHistory'] = [*(quote.get('rateOverrideHistory') or []), {
                'action': 'hotel.booking.rate_override.cleared' if payload.clear_rate_override else 'hotel.booking.rate_override.saved',
                'actorId': actor_id, 'at': datetime.now(UTC).isoformat(), 'bookingId': booking_id,
                'property': property_identity(db_name), 'reason': payload.rate_override_reason,
                'nightlyRate': float(payload.nightly_rate_override) if payload.nightly_rate_override is not None else None,
                'previousTotal': review['previousTotal'], 'total': review['total'], 'reviewHash': review['sourceHash'],
            }]
        saved = await bookings.update(db_name, booking_id, changes)
        from app.services.kalp_hotel.bookings import _serialize_booking
        return _serialize_booking(saved)
