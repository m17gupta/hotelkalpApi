"""Read-only reservation/room status, derived from real booking receipts.

No parallel hold records: unpaid reservations already reserve inventory. These
labels do not change stay status, availability, invoice or checkout policy.
"""
import asyncio
from datetime import datetime, timedelta, UTC
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.services.kalp_hotel.inventory_calendar import value, day, operational


def database(name):
    return get_runtime_motor_database(get_settings(), database_name=name)


def identity(row):
    return str(row.get('id') or row.get('_id') or '')


async def bounded(collection, query, limit=10000):
    rows = await collection.find(query).limit(limit+1).to_list(length=limit+1)
    if len(rows) > limit:
        raise HTTPException(409, 'Room status needs reconciliation before it can be displayed.')
    return rows


def has_receipt(record, currency):
    events = record.get('events', [])
    return any(type(e.get('amountMinor')) is int and e['amountMinor'] > 0
               and e.get('currency') == currency and e.get('mode', 'recorded') == 'recorded'
               and e.get('method') != 'simulation' and operational(e) for e in events) if operational(record) else False


async def booking_rows(name, records):
    eligible = [r for r in records if operational(r)
                and str(r.get('status', '')).lower().replace('-', '_') in {'pending', 'confirmed', 'checked_in'}
                and not value(r, 'isEnquiry', 'is_enquiry', False)]
    if not eligible:
        return records
    db = database(name)
    ids = [identity(r) for r in eligible]
    groups = {'group-'+str(value(r, 'groupId', 'group_id')) for r in eligible if value(r, 'groupId', 'group_id')}
    claims, advances, group_advances = await asyncio.gather(
        bounded(db['hotel_invoice_claims'], {'_id': {'$in': ids}}),
        bounded(db['hotel_booking_advances'], {'_id': {'$in': ids}}),
        bounded(db['hotel_source_advances'], {'_id': {'$in': list(groups)}}))
    claim_map = {identity(r): str(r['invoiceId']) for r in claims}
    invoice_ids = list(set(ids) | groups | set(claim_map.values()))
    invoices = await bounded(db['hotel_invoices'], {'_id': {'$in': invoice_ids}, 'status': 'issued'})
    issued = {identity(r): r for r in invoices}
    ledger = await bounded(db['hotel_finance_events'], {'invoiceId': {'$in': list(issued)}}) if issued else []
    events = {}
    for event in ledger:
        events.setdefault(str(event['invoiceId']), []).append(event)
    receipts = {identity(r): r for r in advances + group_advances}
    states = {}
    from app.services.kalp_hotel.finance_ledger import summarize
    for row in eligible:
        bid = identity(row)
        group = value(row, 'groupId', 'group_id')
        iid = claim_map.get(bid, 'group-'+str(group) if group else bid)
        # Issued finance is authoritative; never reuse allocated advances after
        # a full refund, or interpret simulation/credits as received money.
        paid = False
        if iid in issued:
            try:
                summary = summarize(issued[iid], events.get(iid, []))
                paid = summary['mode'] == 'recorded' and summary['netPaidMinor'] > 0 and not summary['isTest']
            except (HTTPException, KeyError, TypeError, ValueError):
                states[bid] = 'unavailable'
                continue
        else:
            currency = str(row.get('currency') or 'INR').upper()
            paid = has_receipt(receipts.get(bid, {}), currency) or (bool(group) and has_receipt(receipts.get('group-'+str(group), {}), currency))
        states[bid] = 'booked' if paid else 'blocked'
    return [r | ({'reservationStatus': states[identity(r)]} if identity(r) in states else {}) for r in records]


async def room_rows(name, records, selected_day=None):
    if not records:
        return records
    db = database(name)
    from app.services.kalp_hotel.hotel_settings import get_first
    profile = await get_first(name) or {}
    try:
        today = datetime.now(ZoneInfo(profile.get('timezone') or 'Asia/Kolkata')).date()
    except (ValueError, KeyError):
        raise HTTPException(409, 'Review the Hotel timezone before loading room status.') from None
    target = selected_day or today
    # Include checkout-day timed stays and overdue guests still checked in.
    query = {'status': {'$in': ['pending', 'confirmed', 'checked_in', 'checked-in']}, '$or': [
        {'checkIn': {'$lt': (target+timedelta(days=1)).isoformat()}, 'checkOut': {'$gte': target.isoformat()}},
        {'check_in': {'$lt': (target+timedelta(days=1)).isoformat()}, 'check_out': {'$gte': target.isoformat()}},
        *([{'status': {'$in': ['checked_in', 'checked-in']}}] if target == today else [])]}
    stays = await bounded(db['bookings'], query)
    def overlaps(row):
        arrival, departure = day(value(row, 'checkIn', 'check_in')), day(value(row, 'checkOut', 'check_out'))
        if not arrival or not departure or arrival > target:
            return False
        return target < departure or (target == today and str(row.get('status')).replace('-', '_') == 'checked_in') or (
            target == departure and bool(value(row, 'arrivalTime', 'arrival_time')) and value(row, 'departureTime', 'departure_time') != '00:00')
    relevant = [r for r in stays if operational(r) and overlaps(r) and value(r, 'roomNumber', 'room_number') not in (None, '', 'null')
                and not value(r, 'isEnquiry', 'is_enquiry', False)]
    states = await booking_rows(name, relevant)
    by_room = {}
    for row in states:
        key = (str(value(row, 'roomTypeId', 'room_type_id')), str(value(row, 'roomNumber', 'room_number')).strip())
        by_room.setdefault(key, []).append(row.get('reservationStatus', 'unavailable'))
    result = []
    for room in records:
        status = str(room.get('status') or '').lower().replace('_', '-')
        key = (str(value(room, 'roomTypeId', 'room_type_id')), str(value(room, 'roomNumber', 'room_number')).strip())
        active = by_room.get(key, [])
        if status in {'maintenance', 'out-of-order', 'out-of-service'}:
            state = 'out_of_order'
        elif active:
            state = 'booked' if 'booked' in active else 'unavailable' if 'unavailable' in active else 'blocked'
        elif status in {'blocked', 'occupied', 'reserved', 'booked'}:
            state = 'blocked'  # No receipt evidence: never infer a paid booking.
        elif not value(room, 'isActive', 'is_active', True):
            state = 'unavailable'
        else:
            state = 'available'
        result.append(room | {'reservationStatus': state, 'reservationStatusDate': target.isoformat()})
    return result
