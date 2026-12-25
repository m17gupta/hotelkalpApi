from app.services.kalp_hotel.inventory_lock import inventory_lock
"""Daily sellable limits over registered room inventory; samples never count."""
from datetime import date, datetime, timedelta, UTC
from hashlib import sha256
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database

COLLECTION = 'hotel_inventory_limits'

def value(doc, camel, snake=None, default=''):
    return doc.get(camel, doc.get(snake or camel, default))

def operational(doc):
    return not doc.get('sample_data') and not doc.get('sampleData') and not doc.get('isTest') and not doc.get('is_test') and not doc.get('isEnquiry') and not doc.get('is_enquiry')

def day(value):
    try: return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError): return None

def calendar_rows(room_types, rooms, bookings, limits, start, days):
    result=[]
    rooms=[r for r in rooms if operational(r) and value(r,'isActive','is_active',True)]
    bookings=[b for b in bookings if operational(b) and str(b.get('status','pending')).lower().replace('_','-') not in {'cancelled','canceled','checked-out','no-show','rejected'}]
    for rt in room_types:
        if not operational(rt): continue
        rid=str(rt.get('id') or rt['_id']); aliases=({rid,str(rt['_id']),str(rt.get('id') or '')} - {''})
        name=value(rt,'roomName','room_name') or rt.get('name') or rid
        own=[r for r in rooms if str(value(r,'roomTypeId','room_type_id')) in aliases]
        # Only registered physical rooms establish sellable inventory. A type label
        # or legacy roomNumbers list cannot manufacture ten bookable rooms.
        total_rooms=len(own)
        dates={}
        for offset in range(days):
            target=start+timedelta(days=offset)
            active=[b for b in bookings if day(value(b,'checkIn','check_in')) and day(value(b,'checkOut','check_out')) and (day(value(b,'checkIn','check_in')) <= target < day(value(b,'checkOut','check_out')) or (value(b,'arrivalTime','arrival_time') and day(value(b,'checkIn','check_in')) <= target == day(value(b,'checkOut','check_out')) and value(b,'departureTime','departure_time') != '00:00'))]
            known_types={str(t.get('id') or t['_id']) for t in room_types}|{str(t['_id']) for t in room_types}
            unresolved=any(str(value(b,'roomTypeId','room_type_id')) not in known_types for b in active)
            reserved=sum(1 for b in active if str(value(b,'roomTypeId','room_type_id')) in aliases)
            out=sum(1 for r in own if str(r.get('status','')).lower().replace('_','-') in {'maintenance','out-of-order','blocked','out-of-service'})
            available=0 if unresolved else max(0,total_rooms-out-reserved)
            limit=next((x for x in limits if (x.get('roomTypeId') in aliases or x.get('roomTypeId')==rid) and x.get('date')==target.isoformat()),{})
            cap=limit.get('remainingLimit')
            dates[target.isoformat()]={'remaining':0 if limit.get('isBlocked') else max(0,available-limit.get('heldRooms',0)),'availableBeforeLimit':available,'needsReconciliation':unresolved,'reserved':reserved,'isBlocked':bool(limit.get('isBlocked')),'remainingLimit':cap,'revision':limit.get('revision',0)}
        result.append({'roomTypeId':rid,'aliases':list(aliases),'roomType':str(name),'totalRooms':total_rooms,'maxOccupancy':value(rt,'maxOccupancy','max_occupancy',1),'dates':dates})
    return result

async def read_calendar(db_name, start, days, ignore_booking=None):
    db=get_runtime_motor_database(get_settings(),database_name=db_name)
    docs=[]
    for name in ['room_types','rooms','bookings',COLLECTION]:
        query={'date':{'$gte':start.isoformat(),'$lt':(start+timedelta(days=days)).isoformat()}} if name==COLLECTION else {'sampleData':{'$ne':True},'isTest':{'$ne':True}}
        rows=await db[name].find(query).limit(10001).to_list(length=10001)
        if len(rows)>10000: raise HTTPException(409,'Inventory requires a larger reconciliation before editing.')
        if name=='bookings' and ignore_booking: rows=[r for r in rows if str(r.get('id') or r['_id'])!=ignore_booking and str(r['_id'])!=ignore_booking]
        docs.append(rows)
    return calendar_rows(*docs,start,days)

async def save_limit(db_name, payload, actor):
    async with inventory_lock(db_name):
        rows=await read_calendar(db_name,payload.date,1)
        row=next((r for r in rows if payload.room_type_id in r.get('aliases', [r['roomTypeId']]) or r['roomTypeId']==payload.room_type_id),None)
        if not row: raise HTTPException(404,'Registered room type not found.')
        cell=row['dates'][payload.date.isoformat()]
        if payload.remaining_limit is not None and payload.remaining_limit>cell['availableBeforeLimit']:
            raise HTTPException(409,'The limit exceeds available inventory. Refresh and try again.')
        db=get_runtime_motor_database(get_settings(),database_name=db_name)
        key=sha256(f'{payload.room_type_id}:{payload.date.isoformat()}'.encode()).hexdigest()
        doc={'roomTypeId':payload.room_type_id,'date':payload.date.isoformat(),'remainingLimit':payload.remaining_limit,'heldRooms':0 if payload.remaining_limit is None else max(0,cell['availableBeforeLimit']-payload.remaining_limit),'isBlocked':payload.is_blocked,'revision':payload.revision+1,'updatedBy':actor,'updatedAt':datetime.now(UTC)}
        if payload.revision==0:
            try: await db[COLLECTION].insert_one({'_id':key,**doc})
            except DuplicateKeyError: raise HTTPException(409,'Another operator changed this date. Refresh before saving.') from None
        else:
            changed=await db[COLLECTION].update_one({'_id':key,'revision':payload.revision},{'$set':doc})
            if not changed.matched_count: raise HTTPException(409,'Another operator changed this date. Refresh before saving.')
        return {'saved':True,'revision':doc['revision']}

async def ensure_booking_available(db_name, data, ignore_booking=None):
    if str(data.get('status','pending')).lower().replace('_','-') in {'cancelled','canceled','checked-out','no-show','rejected'} or not operational(data): return
    if value(data,'arrivalTime','arrival_time'):
        from app.services.kalp_hotel.booking_times import ensure_timed_available
        return await ensure_timed_available(db_name,data,ignore_booking)
    arrival=day(value(data,'checkIn','check_in'));departure=day(value(data,'checkOut','check_out'))
    if not arrival or not departure or departure<=arrival: raise HTTPException(422,'Arrival and departure must form a valid stay.')
    nights=(departure-arrival).days
    if nights>366: raise HTTPException(422,'Stays longer than 366 nights require separate reservations.')
    room_type=str(value(data,'roomTypeId','room_type_id'))
    rows=await read_calendar(db_name,arrival,nights,ignore_booking)
    row=next((r for r in rows if room_type in r.get('aliases', [r['roomTypeId']]) or r['roomTypeId']==room_type),None)
    if not row: raise HTTPException(422,'Select a registered room type.')
    if any(c['remaining']<1 for c in row['dates'].values()): raise HTTPException(409,'This stay is unavailable or closed on one or more dates.')
    db=get_runtime_motor_database(get_settings(),database_name=db_name)
    rooms=await db['rooms'].find({}).limit(10001).to_list(length=10001)
    bookings=await db['bookings'].find({}).limit(10001).to_list(length=10001)
    if len(rooms)>10000 or len(bookings)>10000: raise HTTPException(409,'Inventory requires reconciliation before assigning a room.')
    validate_room_assignment(data,rooms,bookings,ignore_booking)
    from app.services.kalp_hotel.room_attributes import validate_capacity_availability
    validate_capacity_availability(data,rooms,bookings,row['maxOccupancy'],ignore_booking)



def validate_room_assignment(data, rooms, bookings, ignore_booking=None):
    number=value(data,'roomNumber','room_number',None)
    if number in (None,'','null'): return
    target=str(number).strip()
    if not target: return
    room_type=str(value(data,'roomTypeId','room_type_id'))
    matching=[r for r in rooms if str(value(r,'roomNumber','room_number')).strip()==target and str(value(r,'roomTypeId','room_type_id'))==room_type and operational(r) and value(r,'isActive','is_active',True)]
    if not matching: raise HTTPException(422,'Select a registered active room number in this room type.')
    if len(matching)>1: raise HTTPException(409,'Select an unambiguous active room in this room type.')
    if len(matching)==1 and str(matching[0].get('status','')).lower().replace('_','-') in {'maintenance','out-of-order','blocked','out-of-service'}: raise HTTPException(409,'This room is out of service.')
    arrival=day(value(data,'checkIn','check_in'));departure=day(value(data,'checkOut','check_out'))
    for booking in bookings:
        if not operational(booking) or str(booking.get('id') or booking.get('_id'))==ignore_booking: continue
        if str(booking.get('status','pending')).lower().replace('_','-') in {'cancelled','canceled','checked-out','no-show','rejected'}: continue
        if str(value(booking,'roomNumber','room_number')).strip()!=target: continue
        if value(data,'arrivalTime','arrival_time') or value(booking,'arrivalTime','arrival_time'):
            from app.services.kalp_hotel.booking_times import interval
            timezone=value(data,'bookingTimezone','booking_timezone') or value(booking,'bookingTimezone','booking_timezone')
            a,z=interval(data,timezone);start,end=interval(booking,timezone)
            if start<z and a<end: raise HTTPException(409,'This room already has an overlapping reservation.')
            continue
        start=day(value(booking,'checkIn','check_in'));end=day(value(booking,'checkOut','check_out'))
        if not start or not end or (start<departure and arrival<end): raise HTTPException(409,'This room already has an overlapping reservation.')
