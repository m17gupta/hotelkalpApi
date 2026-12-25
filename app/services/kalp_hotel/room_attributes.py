from fastapi import HTTPException
from app.repositories.kalp_hotel import room_types, rooms
from app.schemas.kalp_hotel.room_attributes import validate_attributes


async def future_bookings(db_name):
    from datetime import datetime, UTC
    from app.repositories.kalp_hotel import bookings
    rows = await bookings.list_all(db_name)
    if len(rows) >= 1000:
        raise HTTPException(409, 'Review reservation inventory before changing capacity in this large hotel.')
    return [b for b in rows if not b.is_test and not b.sample_data and not b.is_enquiry and str(b.check_out)[:10] >= datetime.now(UTC).date().isoformat()
            and str(b.status).lower().replace('_', '-') not in {'cancelled', 'canceled', 'checked-out', 'no-show', 'rejected'}]


def effective_room(room, room_type):
    defaults = {d.key: d.default_value for d in room_type.attributes if d.default_value is not None} if room_type else {}
    return room.model_dump(by_alias=True) | {
        'effectiveMaxOccupancy': room.max_occupancy_override if room.max_occupancy_override is not None else room_type.max_occupancy if room_type else None,
        'effectiveSize': (room.size_override or (room_type.size if room_type else None)),
        'effectiveAttributes': defaults | room.attribute_overrides,
        'effectiveAttributeLabels': {d.key: d.label + (f' ({d.unit})' if d.unit else '') for d in room_type.attributes} if room_type else {},
        'roomAttributesVersion': 1,
    }


async def validate_room(db_name, data, existing=None, *, inventory=None, known_type=None, name_validated=False):
    merged = (existing.model_dump() if existing else {}) | data
    if not existing or 'room_number' in data:
        number = str(merged.get('room_number', '')).strip()
        if not number: raise HTTPException(422, 'Enter a room number.')
        if any(str(row.room_number).strip().casefold() == number.casefold() and (not existing or row.id != existing.id) for row in (inventory if inventory is not None else await rooms.list_all(db_name))):
            raise HTTPException(409, 'Room number already exists in this business.')
        data['room_number'] = number
    room_type = known_type if known_type is not None and str(known_type.id)==merged.get('room_type_id') else await room_types.get_by_id(db_name, merged.get('room_type_id', ''))
    if not room_type:
        raise HTTPException(422, 'Select a room type belonging to this hotel.')
    if not name_validated and (not existing or merged.get('room_type_id') != existing.room_type_id):
        from app.services.kalp_hotel.room_type_options import require_name
        await require_name(db_name, room_type.name)
    try:
        validate_attributes(room_type.attributes, merged.get('attribute_overrides', {}))
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if 'amenity_ids' in data and (data['amenity_ids'] or existing):
        from app.services.kalp_hotel.amenity_options import validate
        await validate(db_name, data['amenity_ids'], existing.amenity_ids if existing else [], kind='room', active_only=True)
    if existing and ('max_occupancy_override' in data or ('room_type_id' in data and data['room_type_id']!=existing.room_type_id)):
        capacity = merged.get('max_occupancy_override') or room_type.max_occupancy
        for booking in await future_bookings(db_name):
            if str(booking.room_number) == str(existing.room_number) and booking.room_type_id == existing.room_type_id:
                if booking.adults + booking.children > capacity or merged.get('room_type_id') != existing.room_type_id:
                    raise HTTPException(409, 'Reassign future reservations before reducing this room capacity or changing its type.')


async def validate_type(db_name, data, existing=None):
    merged = (existing.model_dump() if existing else {}) | data
    label = data.get('room_name', data.get('roomName', merged.get('name', '')))
    if not existing or label != existing.name:
        from app.services.kalp_hotel.room_type_options import require_name
        await require_name(db_name, label)
    if 'amenity_ids' in data:
        from app.services.kalp_hotel.amenity_options import validate
        await validate(db_name,data['amenity_ids'],existing.amenity_ids if existing else [],kind='room',active_only=True)
    from decimal import Decimal, InvalidOperation
    try:
        charge=Decimal(str(merged.get('extra_person_price') or 0))
        if not charge.is_finite() or charge<0 or charge*100 != (charge*100).to_integral_value():raise ValueError()
    except (ValueError,InvalidOperation):
        raise HTTPException(422,'Enter an extra-person nightly charge with up to two decimal places.') from None
    normal = merged.get('default_occupancy')
    if normal is not None and normal > merged.get('max_occupancy', 1):
        raise HTTPException(422, 'Default occupancy cannot exceed the maximum occupancy.')
    definitions = data.get('attributes', existing.attributes if existing else [])
    try:
        validate_attributes(definitions)
        if existing and 'attributes' in data:
            for room in await rooms.list_all(db_name, room_type_id=existing.id):
                validate_attributes(definitions, room.attribute_overrides)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if existing and 'max_occupancy' in data and data['max_occupancy'] < existing.max_occupancy:
        inventory = {str(r.room_number): r for r in await rooms.list_all(db_name, room_type_id=existing.id)}
        for booking in await future_bookings(db_name):
            if booking.room_type_id != existing.id: continue
            room = inventory.get(str(booking.room_number))
            capacity = room.max_occupancy_override if room and room.max_occupancy_override is not None else data['max_occupancy']
            if booking.adults + booking.children > capacity:
                raise HTTPException(409, 'Reassign future reservations before reducing the room type capacity.')


async def ensure_capacity(db_name, data):
    if str(data.get('status', 'pending')).lower().replace('_', '-') in {'cancelled', 'canceled', 'checked-out', 'no-show', 'rejected'}:
        return
    room_type = await room_types.get_by_id(db_name, data.get('room_type_id', ''))
    if not room_type:
        raise HTTPException(422, 'Select a registered room type.')
    capacity = room_type.max_occupancy
    number = data.get('room_number')
    if number in (None, '', 'null') or (isinstance(number, str) and not number.strip()):
        data['room_number'] = None
    else:
        number_str = str(number).strip()
        data['room_number'] = number_str
        business_matches = [r for r in await rooms.list_all(db_name) if str(r.room_number).strip()==number_str and r.is_active and not r.is_test and not r.sample_data]
        if len(business_matches)>1:
            raise HTTPException(409,'This room number is duplicated in the business. Reconcile the existing room identities before reserving it.')
        matches = [r for r in await rooms.list_all(db_name, room_type_id=room_type.id) if str(r.room_number).strip() == number_str and r.is_active and not r.is_test and not r.sample_data]
        if len(matches) > 1:
            raise HTTPException(422, 'Select an unambiguous active room in this room type.')
        elif len(matches) == 1:
            capacity = matches[0].max_occupancy_override if matches[0].max_occupancy_override is not None else capacity
    adults, children = data.get('adults', 1), data.get('children', 0)
    if adults < 1 or children < 0 or adults + children > capacity:
        raise HTTPException(422, f'Guest count exceeds the effective room capacity ({capacity}). Assign a suitable room or adjust guest counts.')


def validate_capacity_availability(data, rooms_data, bookings_data, default_capacity, ignore_booking=None):
    """Fit unassigned reservations into remaining capacity at every overlap boundary."""
    from app.services.kalp_hotel.inventory_calendar import value, operational
    from app.services.kalp_hotel.booking_times import interval
    room_type = str(value(data, 'roomTypeId', 'room_type_id'))
    rooms_data = [r for r in rooms_data if str(value(r, 'roomTypeId', 'room_type_id')) == room_type and operational(r) and value(r, 'isActive', 'is_active', True)
                  and str(r.get('status', '')).lower().replace('_', '-') not in {'maintenance', 'out-of-order', 'blocked', 'out-of-service'}]
    if not rooms_data:
        return
    bookings_data = [b for b in bookings_data if str(value(b, 'roomTypeId', 'room_type_id')) == room_type and operational(b)
                     and str(b.get('id') or b.get('_id')) != ignore_booking and str(b.get('_id')) != ignore_booking
                     and str(b.get('status', 'pending')).lower().replace('_', '-') not in {'cancelled', 'canceled', 'checked-out', 'no-show', 'rejected'}]
    timezone = value(data, 'bookingTimezone', 'booking_timezone') or next((value(b, 'bookingTimezone', 'booking_timezone') for b in bookings_data if value(b, 'bookingTimezone', 'booking_timezone')), 'UTC')
    start, end = interval(data, timezone)
    overlaps = []
    for booking in bookings_data:
        try: a, z = interval(booking, timezone)
        except HTTPException: raise HTTPException(409, 'Existing reservation dates require reconciliation.') from None
        if a < end and start < z: overlaps.append((booking, a, z))
    for point in {start} | {a for _, a, _ in overlaps if start < a < end}:
        active = [b for b, a, z in overlaps if a <= point < z] + [data]
        available = {str(value(r, 'roomNumber', 'room_number')): value(r, 'maxOccupancyOverride', 'max_occupancy_override', None) or default_capacity for r in rooms_data}
        if len(available) != len(rooms_data): raise HTTPException(409, 'Duplicate room numbers require reconciliation.')
        unassigned = []
        for booking in active:
            guests = value(booking, 'adults', default=1) + value(booking, 'children', default=0)
            number = value(booking, 'roomNumber', 'room_number', None)
            if number in (None, ''): unassigned.append(guests)
            elif available.pop(str(number), 0) < guests:
                raise HTTPException(409, 'The assigned room cannot accommodate the overlapping reservation. Review room capacity and assignments.')
        capacities = sorted(available.values(), reverse=True)
        if len(unassigned) > len(capacities) or any(guests > capacity for guests, capacity in zip(sorted(unassigned, reverse=True), capacities)):
            raise HTTPException(409, 'No suitable room capacity remains for these guests during this stay.')
