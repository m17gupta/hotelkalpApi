"""Property-scoped booking movement and nightly commitments; no revenue estimates."""
from datetime import date, datetime, timedelta, UTC
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database
from app.services.kalp_hotel.inventory_calendar import operational, day, value
from app.services.kalp_hotel.booking_times import field as time_field, interval as timed_interval
from app.repositories.kalp_hotel.booking_sources import DIRECT_SOURCES
from app.schemas.kalp_hotel.booking_report import BookingReportAnalytics
from app.services.kalp_hotel.booking_dimensions import BookingDimensions, room_type_identity
from bson import ObjectId

COMMITTED = {'confirmed', 'checked-in', 'checked-out', 'completed'}
PENDING = {'pending', 'draft'}
CANCELLED = {'cancelled', 'canceled', 'rejected', 'no-show'}
# Six calendar months, including the final selected civil day.
MAX_REPORT_DAYS = 186


def source_identity(booking):
    identity = value(booking, 'bookingSourceId', 'booking_source_id', None)
    return identity if isinstance(identity, str) and identity.strip() and len(identity) <= 200 else None


def empty_source_metrics():
    return dict(eligibleBookings=0, arrivals=0, departures=0, committedRoomNights=0,
                pendingRoomNights=0, arrivalBookedNights=0)


def source_analytics(buckets, labels, sources, weekdays):
    catalog = {str(row['_id']): row for row in DIRECT_SOURCES}
    seen = set()
    for row in sources:
        identity = str(row['_id'])
        if identity in seen:
            raise HTTPException(409, 'Booking-source identities require reconciliation.')
        seen.add(identity)
        catalog[identity] = row
    totals = empty_source_metrics()
    items = []
    for identity, counts in buckets.items():
        for key, amount in counts.items(): totals[key] += amount
        source = catalog.get(identity)
        if identity is None:
            name, state = 'Unknown / unassigned', 'unassigned'
        elif source and isinstance(source.get('name'), str) and source['name'].strip():
            name = source['name'].strip()
            state = 'active' if source.get('active', True) else 'archived'
        else:
            saved = labels.get(identity, set())
            name, state = next(iter(saved)) if len(saved) == 1 else 'Unknown source', 'unresolved'
        items.append(dict(key='source:' + identity if identity else 'unassigned', sourceId=identity,
                          name=name, sourceState=state, **counts,
                          averageStayNights=round(counts['arrivalBookedNights']/counts['arrivals'], 2) if counts['arrivals'] else None))
    totals['averageStayNights'] = round(totals['arrivalBookedNights']/totals['arrivals'], 2) if totals['arrivals'] else None
    items.sort(key=lambda row: (row['sourceId'] is None, -row['eligibleBookings'], row['name'].casefold(), row['key']))
    return BookingReportAnalytics(
        bookingSources={'totals': totals, 'items': items,
            'basis': 'Saved booking-source identity for valid committed or pending bookings in this report. Cancelled, rejected, no-show, unknown-status, enquiry and sample/test records are excluded. Current catalog names include archived sources; unresolved IDs retain an unambiguous saved label. Missing IDs remain unassigned. Average stay is full booked nights for arrivals in the selected dates divided by those arrivals, rounded to two decimals; day-use stays contribute zero nights. This is not marketing attribution or revenue.'},
        weekdayArrivals={'totalArrivals': sum(weekdays),
            'items': [{'isoWeekday': index + 1, 'arrivals': count} for index, count in enumerate(weekdays)],
            'basis': 'Eligible booked arrivals by saved local civil arrival date; ISO weekday 1 is Monday and 7 is Sunday. These are scheduled booking movements, not actual check-in evidence.'},
        occasions={'basis': 'Visit purpose is reported separately in visitPurposes. No structured event or occasion identity is recorded. Notes, guest identities, dates and calendar events are not used to infer an occasion.'},
    ).model_dump()


def valid_day_use(booking):
    # Canonical timed reservations preserve their timezone and both local clocks.
    # Reuse that validation without inventing a timezone for incomplete records.
    if not all(time_field(booking, name) for name in ('arrival_time', 'departure_time', 'booking_timezone', 'room_number')):
        return False
    if any(day(time_field(booking, snake)) != day(value(booking, camel, snake))
           for camel, snake in (('checkIn', 'check_in'), ('checkOut', 'check_out'))):
        return False
    try:
        arrival, departure = timed_interval(booking, None)
        return timedelta(0) < departure - arrival <= timedelta(days=366)
    except HTTPException:
        return False


def summarize(bookings, rooms, start, end, groups=(), sources=(), room_types=()):
    if not 1 <= (end-start).days <= MAX_REPORT_DAYS:
        raise HTTPException(422, f'Choose a reporting period of 1 to {MAX_REPORT_DAYS} days.')
    daily = {(start+timedelta(days=i)).isoformat(): {'committedRoomNights': 0, 'pendingRoomNights': 0, 'arrivals': 0, 'departures': 0}
             for i in range((end-start).days)}
    totals = {'bookings': 0, 'arrivals': 0, 'departures': 0, 'committedRoomNights': 0,
              'pendingRoomNights': 0, 'cancelledOrRejected': 0, 'unknownStatus': 0}
    invalid = 0
    items = []
    source_counts = {None: empty_source_metrics()}
    source_labels = {}
    weekdays = [0] * 7
    dimensions = BookingDimensions(start, end, room_types)
    travel_groups = {str(group['_id']) for group in groups if group.get('travelBookingId')}
    for booking in bookings:
        if not operational(booking): continue
        check_in, check_out = day(value(booking, 'checkIn', 'check_in')), day(value(booking, 'checkOut', 'check_out'))
        if not check_in or not check_out or check_out < check_in or (check_out == check_in and not valid_day_use(booking)):
            invalid += 1
            continue
        if not (check_in < end and check_out > start or start <= check_out < end): continue
        status = str(booking.get('status') or 'unknown').lower().replace('_', '-')
        nights = max(0, (min(check_out, end)-max(check_in, start)).days)
        active = status in COMMITTED | PENDING
        if active:
            arrival = int(start <= check_in < end)
            departure = int(start <= check_out < end)
            totals['arrivals'] += arrival
            totals['departures'] += departure
            metric = 'committedRoomNights' if status in COMMITTED else 'pendingRoomNights'
            dimensions.add(booking, check_in, check_out, nights, arrival, departure, metric)
            totals[metric] += nights
            identity = source_identity(booking)
            counts = source_counts.setdefault(identity, empty_source_metrics())
            counts['eligibleBookings'] += 1
            counts['arrivals'] += arrival
            counts['departures'] += departure
            counts[metric] += nights
            if arrival:
                counts['arrivalBookedNights'] += (check_out-check_in).days
                weekdays[check_in.isoweekday()-1] += 1
                daily[check_in.isoformat()]['arrivals'] += 1
            if departure:
                daily[check_out.isoformat()]['departures'] += 1
            label = value(booking, 'bookingSource', 'booking_source', None)
            if identity and isinstance(label, str) and label.strip():
                source_labels.setdefault(identity, set()).add(label.strip())
            for offset in range(nights): daily[(max(check_in,start)+timedelta(days=offset)).isoformat()][metric] += 1
        elif status in CANCELLED: totals['cancelledOrRejected'] += 1
        else: totals['unknownStatus'] += 1
        items.append({'id': str(booking.get('id') or booking['_id']),
            'reference': str(value(booking, 'bookingRef', 'booking_ref') or booking.get('id') or booking['_id']),
            'checkIn': check_in.isoformat(), 'checkOut': check_out.isoformat(),
            'roomNumber': str(value(booking, 'roomNumber', 'room_number') or ''),
            'status': status, 'roomNights': nights if active else 0,
            'source': 'Travel-linked' if booking.get('travelBookingId') or booking.get('travelAllocationPlanId') or str(booking.get('groupId')) in travel_groups else 'Hotel'})
    registered = sum(1 for room in rooms if operational(room) and value(room, 'isActive', 'is_active', True))
    totals['bookings'] = len(items)
    analytics = source_analytics(source_counts, source_labels, sources, weekdays)
    return {'start': start.isoformat(), 'endExclusive': end.isoformat(), 'days': (end-start).days,
            'summary': totals, 'currentRegisteredRooms': registered,
            'invalidDateRecords': invalid, 'items': sorted(items,key=lambda row:(row['checkIn'],row['reference'],row['id'])),
            'daily': [{'date': target, **metrics} for target,metrics in daily.items()],
            'basis': 'Booking dates, departure day excluded from room-nights. This is not measured occupancy, revenue or a live availability quote. Current room inventory is not a historical capacity snapshot.',
            **analytics, **dimensions.render(analytics['bookingSources']['totals'])}


async def load_report_data(name):
    """One bounded, projected read shared by daily and monthly report contracts."""
    db=get_hotel_database(get_settings(),database_name=name)
    docs=[]
    for collection in ('bookings','rooms'):
        fields = ('id','checkIn','check_in','checkOut','check_out','status','bookingRef','booking_ref',
                  'roomNumber','room_number','groupId','travelBookingId','travelAllocationPlanId',
                  'isEnquiry','is_enquiry','arrivalTime','arrival_time','departureTime','departure_time',
                  'bookingTimezone','booking_timezone','bookingSourceId','booking_source_id',
                  'bookingSource','booking_source','roomTypeId','room_type_id','roomTypeName','room_type_name',
                  'visitPurpose','visit_purpose') if collection=='bookings' else ('isActive','is_active')
        projection={key:1 for key in (*fields,'sampleData','sample_data','isTest','is_test')}
        rows=await db[collection].find({}, projection).limit(10001).to_list(length=10001)
        if len(rows)>10000: raise HTTPException(409, 'This property needs a paginated reporting pipeline; no partial totals were returned.')
        docs.append(rows)
    group_ids=list({row['groupId'] for row in docs[0] if row.get('groupId')})
    groups=await db['hotel_reservation_groups'].find({'_id':{'$in':group_ids}}, {'travelBookingId':1}).limit(10001).to_list(length=10001) if group_ids else []
    if len(groups)>10000: raise HTTPException(409,'Group history exceeds this reporting limit.')
    identities = {identity for row in docs[0] if (identity := source_identity(row)) is not None}
    selectors = list(identities) + [ObjectId(identity) for identity in identities if ObjectId.is_valid(identity)]
    sources = await db['hotel_booking_sources'].find({'_id': {'$in': selectors}}, {'name': 1, 'active': 1}).limit(10001).to_list(length=10001) if selectors else []
    if len(sources)>10000: raise HTTPException(409,'Booking-source catalog exceeds this reporting limit; no partial totals were returned.')
    type_ids = {identity for row in docs[0] if (identity := room_type_identity(row)) is not None}
    type_selectors = list(type_ids) + [ObjectId(identity) for identity in type_ids if ObjectId.is_valid(identity)]
    room_types = await db['room_types'].find({'$or': [{'_id': {'$in': type_selectors}}, {'id': {'$in': list(type_ids)}}]},
        {'id':1,'roomName':1,'room_name':1,'name':1,'isTest':1,'is_test':1,'sampleData':1,'sample_data':1}).limit(10001).to_list(length=10001) if type_ids else []
    if len(room_types)>10000: raise HTTPException(409,'Room-type catalog exceeds this reporting limit; no partial totals were returned.')
    return (*docs, groups, sources, room_types)


async def read_report(name, start, end):
    if not 1 <= (end-start).days <= MAX_REPORT_DAYS: raise HTTPException(422, f'Choose a reporting period of 1 to {MAX_REPORT_DAYS} days.')
    bookings, rooms, groups, sources, room_types = await load_report_data(name)
    return summarize(bookings,rooms,start,end,groups,sources,room_types) | {'generatedAt':datetime.now(UTC).isoformat(),
                                        'propertyId':None}
