"""Explicit current occupancy and recorded cash movement, never revenue estimates."""
from collections import defaultdict
from datetime import datetime, date, time, timedelta, UTC
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from app.services.kalp_hotel.mobile_operations import database, OPERATIONAL
from app.services.kalp_hotel.inventory_calendar import day, value, operational
from app.services.kalp_hotel import hotel_settings
from app.services.kalp_hotel.booking_report import MAX_REPORT_DAYS


async def timezone(name):
    config = await hotel_settings.get_first(name)
    name = (config or {}).get('timezone') or 'UTC'
    try: return name, ZoneInfo(name)
    except (ValueError, TypeError, KeyError):
        raise hotel_settings.invalid_timezone() from None


def current_occupancy(rooms, bookings, target):
    result = {'available': False, 'date': target.isoformat(), 'basis': 'Checked-in rooms divided by active rooms currently in service. Maintenance/out-of-order rooms are excluded; this is a current snapshot, not historical occupancy.'}
    available = [room for room in rooms if operational(room) and value(room,'isActive','is_active',True) and str(room.get('status','')).lower().replace('_','-') not in {'maintenance','out-of-order','closed'}]
    numbers = [str(value(room,'roomNumber','room_number') or '').strip() for room in available]
    if not numbers or any(not n for n in numbers) or len(numbers)!=len(set(numbers)):
        return {**result, 'reason': 'Active room identities or capacity need review.'}
    occupied = []
    for stay in bookings:
        if not operational(stay) or str(stay.get('status','')).replace('_','-')!='checked-in': continue
        arrive, leave = day(value(stay,'checkIn','check_in')), day(value(stay,'checkOut','check_out'))
        number = str(value(stay,'roomNumber','room_number') or '').strip()
        if not arrive or not leave or leave<=arrive or number not in numbers:
            return {**result, 'reason': 'A checked-in stay has incomplete dates or room assignment.'}
        # An overdue checked-in stay still occupies a room until actual checkout.
        if arrive>target: return {**result, 'reason': 'A checked-in stay has a future arrival date.'}
        occupied.append(number)
    if len(occupied)!=len(set(occupied)):
        return {**result, 'reason': 'Multiple checked-in stays claim the same room.'}
    return {**result, 'available': True, 'occupiedRooms': len(occupied), 'inServiceRooms': len(numbers), 'percent': round(len(occupied)*100/len(numbers),2)}


async def occupancy(name, target, zone):
    if target!=datetime.now(zone).date(): return {'available':False,'reason':'Historical room capacity and checkout snapshots are not available.'}
    db = database(name)
    rooms = await db['rooms'].find(OPERATIONAL).limit(10001).to_list(length=10001)
    bookings = await db['bookings'].find({**OPERATIONAL,'status':{'$in':['checked_in','checked-in']}}).limit(10001).to_list(length=10001)
    if len(rooms)>10000 or len(bookings)>10000: return {'available':False,'reason':'This property needs a larger reporting pipeline; no partial occupancy was returned.'}
    return current_occupancy(rooms,bookings,target)


def summarize_receipts(ledger, advances, start, end, zone):
    buckets = defaultdict(lambda: {'receiptsMinor':0,'refundsMinor':0})
    for is_ledger,row in [(False,row) for row in advances]+[(True,row) for row in ledger]:
        if row.get('collector')=='agent': continue  # Guest paid the agent; not a hotel cash receipt or settled payout.
        if is_ledger and (row.get('mode')!='recorded' or row.get('bookingAdvanceId') or row.get('advanceId')): continue
        if row.get('isTest') or row.get('seedBatchId'): continue
        when = row.get('createdAt')
        if not isinstance(when,datetime): raise HTTPException(409,'Receipt timestamps need reconciliation.')
        local = when.replace(tzinfo=UTC).astimezone(zone).date() if when.tzinfo is None else when.astimezone(zone).date()
        if not start<=local<end: continue
        kind = row.get('kind','receipt')
        if kind=='credit': continue  # A credit reduces payable, but does not move cash.
        amount,currency = row.get('amountMinor'),row.get('currency')
        if kind not in {'receipt','refund'} or not isinstance(amount,int) or isinstance(amount,bool) or amount<=0 or not isinstance(currency,str) or len(currency)!=3:
            raise HTTPException(409,'Receipt amounts or currencies need reconciliation.')
        buckets[(local.isoformat(),currency)]['receiptsMinor' if kind=='receipt' else 'refundsMinor'] += amount
    daily = [{'date':date_key,'currency':currency,**counts,'netReceiptsMinor':counts['receiptsMinor']-counts['refundsMinor']} for (date_key,currency),counts in sorted(buckets.items())]
    totals = defaultdict(lambda: {'receiptsMinor':0,'refundsMinor':0})
    for row in daily:
        for field in ('receiptsMinor','refundsMinor'): totals[row['currency']][field] += row[field]
    return {'available':True,'start':start.isoformat(),'endExclusive':end.isoformat(),'timezone':str(zone),
            'totals':[{'currency':currency,**counts,'netReceiptsMinor':counts['receiptsMinor']-counts['refundsMinor']} for currency,counts in sorted(totals.items())],
            'daily':daily,'basis':'Operator-recorded receipts minus recorded refunds, by recorded event date in the property timezone. Advance allocation is not counted again. Credits, simulations and accounting revenue are excluded; currencies are never combined.'}


async def receipts(name, start, end):
    if not 1<=(end-start).days<=MAX_REPORT_DAYS: raise HTTPException(422,f'Choose 1 to {MAX_REPORT_DAYS} days for receipts.')
    _, zone = await timezone(name)
    lower = datetime.combine(start,time.min,zone).astimezone(UTC)
    upper = datetime.combine(end,time.min,zone).astimezone(UTC)
    window = {'$gte':lower,'$lt':upper}
    db = database(name)
    ledger = await db['hotel_finance_events'].find({**OPERATIONAL,'createdAt':window,'mode':'recorded'}).limit(10001).to_list(length=10001)
    advances = []
    for collection in ('hotel_booking_advances','hotel_source_advances'):
        docs = await db[collection].find({'events.createdAt':window},{'events':1}).limit(10001).to_list(length=10001)
        if len(docs)>10000: raise HTTPException(409,'Receipt reporting limit reached; no partial totals were returned.')
        for doc in docs:
            advances.extend(doc.get('events',[]))
            if len(advances)+len(ledger)>10000: raise HTTPException(409,'Receipt reporting limit reached; no partial totals were returned.')
    if len(ledger)>10000: raise HTTPException(409,'Receipt reporting limit reached; no partial totals were returned.')
    return summarize_receipts(ledger,advances,start,end,zone)
