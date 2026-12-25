"""Optional time-slot reservations. Date-only stays retain midnight boundaries."""
from datetime import datetime, timedelta, UTC
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database


def field(data, name):
    pieces = name.split('_')
    camel = pieces[0] + ''.join(p.title() for p in pieces[1:])
    return data.get(name, data.get(camel))


def local_instant(day, clock, timezone):
    try:
        zone = ZoneInfo(timezone)
        naive = datetime.strptime(f'{str(day)[:10]} {clock}', '%Y-%m-%d %H:%M')
        first = naive.replace(tzinfo=zone, fold=0)
        second = naive.replace(tzinfo=zone, fold=1)
        if first.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != naive or first.utcoffset() != second.utcoffset():
            raise ValueError('Ambiguous or nonexistent local time')
        return first.astimezone(UTC)
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        raise HTTPException(422, 'Use a valid hotel timezone and unambiguous local arrival/departure times.') from None


def interval(data, fallback_timezone):
    timezone = field(data, 'booking_timezone') or fallback_timezone
    arrival, departure = field(data, 'arrival_time'), field(data, 'departure_time')
    return (local_instant(field(data, 'check_in'), arrival or '00:00', timezone),
            local_instant(field(data, 'check_out'), departure or '00:00', timezone))


async def normalize_times(db_name, data):
    arrival, departure = field(data, 'arrival_time'), field(data, 'departure_time')
    if not arrival and not departure:
        return data
    if not arrival or not departure:
        raise HTTPException(422, 'Both arrival and departure times are required.')
    timezone = field(data, 'booking_timezone')
    if not timezone:
        from app.services.kalp_hotel.hotel_settings import get_first
        profile = await get_first(db_name) or {}
        timezone = profile.get('timezone')
    if not timezone:
        raise HTTPException(422, 'Save the business timezone in Business Profile before using timed reservations.')
    start, end = interval(data, timezone)
    if end <= start or end-start > timedelta(days=366):
        raise HTTPException(422, 'Departure must be after arrival, within 366 days.')
    if not field(data, 'room_number'):
        raise HTTPException(422, 'Timed reservations require an assigned room.')
    return data | {'arrival_time': arrival, 'departure_time': departure, 'booking_timezone': timezone,
                   'arrival_at': start.isoformat(), 'departure_at': end.isoformat(),
                   'nights': (datetime.fromisoformat(str(field(data,'check_out'))[:10])-datetime.fromisoformat(str(field(data,'check_in'))[:10])).days}


async def ensure_timed_available(db_name, data, ignore_booking=None):
    from app.services.kalp_hotel.inventory_calendar import operational, value, validate_room_assignment
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    records = []
    for name in ['room_types', 'rooms', 'bookings', 'hotel_inventory_limits']:
        rows = await db[name].find({}).limit(10001).to_list(length=10001)
        if len(rows) > 10000:
            raise HTTPException(409, 'Inventory requires reconciliation before booking a time slot.')
        records.append(rows)
    types, rooms, bookings, limits = records
    bookings = [b for b in bookings if operational(b) and str(b.get('id') or b.get('_id')) != ignore_booking and str(b.get('_id')) != ignore_booking
                and str(b.get('status','pending')).lower().replace('_','-') not in {'cancelled','canceled','checked-out','no-show','rejected'}]
    timezone = field(data, 'booking_timezone')
    start, end = interval(data, timezone)
    rid = str(field(data, 'room_type_id'))
    selected_type = next((t for t in types if rid in {str(t.get('id')),str(t.get('_id'))}), None)
    if not selected_type:
        raise HTTPException(422, 'Select a registered room type.')
    aliases = {rid, str(selected_type.get('_id')), str(selected_type.get('id'))}
    capacity = sum(1 for r in rooms if str(value(r,'roomTypeId','room_type_id')) in aliases and operational(r) and value(r,'isActive','is_active',True)
                   and str(r.get('status','')).lower().replace('_','-') not in {'maintenance','out-of-order','blocked','out-of-service'})
    if not capacity:
        raise HTTPException(409, 'No registered active rooms are available for this room type.')
    overlaps = []
    known = {str(t.get('id') or t.get('_id')) for t in types} | {str(t.get('_id')) for t in types}
    for b in bookings:
        try: a,z = interval(b, timezone)
        except HTTPException: raise HTTPException(409, 'Existing reservation times require reconciliation.') from None
        if a < end and start < z:
            if str(value(b,'roomTypeId','room_type_id')) not in known:
                raise HTTPException(409, 'Existing reservation room types require reconciliation.')
            if str(value(b,'roomTypeId','room_type_id')) in aliases: overlaps.append((a,z))
    cursor = start.astimezone(ZoneInfo(timezone)).date()
    last = (end-timedelta(microseconds=1)).astimezone(ZoneInfo(timezone)).date()
    while cursor <= last:
        limit = next((l for l in limits if l.get('roomTypeId') in aliases and l.get('date') == cursor.isoformat()), {})
        if limit.get('isBlocked'): raise HTTPException(409, 'This time slot includes a closed date.')
        a = max(start, local_instant(cursor, '00:00', timezone)); z = min(end, local_instant(cursor+timedelta(days=1), '00:00', timezone))
        points = {a} | {max(a,x) for x,y in overlaps if x<z and a<y}
        if any(sum(x<=point<y for x,y in overlaps)+1+limit.get('heldRooms',0)>capacity for point in points):
            raise HTTPException(409, 'No room capacity remains for this time slot.')
        cursor += timedelta(days=1)
    validate_room_assignment(data, rooms, bookings, ignore_booking)
    from app.services.kalp_hotel.room_attributes import validate_capacity_availability
    validate_capacity_availability(data, rooms, bookings, value(selected_type, "maxOccupancy", "max_occupancy", 1), ignore_booking)
