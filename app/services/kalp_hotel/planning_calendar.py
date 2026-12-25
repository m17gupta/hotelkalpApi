"""Business-owned planning over canonical rates; no booking repricing or property selection."""
import asyncio
from calendar import monthrange
from datetime import date, datetime, timedelta, UTC
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import holidays
import pytz
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database
from app.services.kalp_hotel.hotel_settings import get_first as hotel_profile
from app.repositories.kalp_hotel.compatibility import map_identity
from app.services.kalp_hotel.inventory_calendar import operational, value, day
from app.services.kalp_hotel.rate_calendar import calendar

VERSION = 'hotel.planning.v1'

def database(name):
    return get_hotel_database(get_settings(), database_name=name)

def add_months(start, months):
    index = start.month - 1 + months
    return date(start.year + index // 12, index % 12 + 1, min(start.day, monthrange(start.year + index // 12, index % 12 + 1)[1]))

def country_code(raw):
    text = str(raw or '').strip()
    if text.upper() in pytz.country_names: return text.upper()
    return next((code for code, name in pytz.country_names.items() if name.casefold() == text.casefold()), None)

@lru_cache(maxsize=1024)
def country_year(country, year):
    # Shared immutable public data, never hotel prices, notes or guest information.
    sample = holidays.country_holidays(country)
    categories = tuple(c for c in ('public', 'optional', 'observance') if c in sample.supported_categories)
    entries = holidays.country_holidays(country, years=[year], categories=categories or None, language='en_US')
    return tuple((d.isoformat(), name) for d, name in sorted(entries.items()))

def festivals(country, start, end):
    if not country: return [], 'Set the hotel country in Hotel profile to show national festivals.'
    try:
        rows = [dict(id=f'{country}:{d}', date=d, title=label, kind='national', source='Python Holidays',
                     sourceUrl='https://holidays.readthedocs.io/', datasetVersion=holidays.__version__)
                for year in range(start.year, end.year + 1) for d, label in country_year(country, year) if start.isoformat() <= d < end.isoformat()]
        return rows, 'National holidays and supported observances. Lunar or estimated dates may be revised; regional coverage varies.'
    except (NotImplementedError, ValueError):
        return [], 'National festival coverage is unavailable for this country.'

async def rows(db, name, query=None, projection=None):
    result = await db[name].find(query or {}, projection).limit(10001).to_list(length=10001)
    if len(result) > 10000: raise HTTPException(409, 'This calendar needs a narrower server query before it can be loaded.')
    return [map_identity(r) for r in result]

def own_rule_id(kind, target):
    return 'calendar-' + sha256(f'{kind}:{target}'.encode()).hexdigest()[:40]

def project_types(types, rules, bookings, start, end):
    result=[]
    for kind in types:
        if not operational(kind): continue
        identity = str(kind['id'])
        own = [r for r in rules if str(value(r, 'roomTypeId', 'room_type_id')) == identity and operational(r)]
        normal = int(value(kind, 'defaultOccupancy', 'default_occupancy', None) or value(kind, 'maxOccupancy', 'max_occupancy', 1))
        nightly = calendar(Decimal(str(value(kind, 'basePrice', 'base_price', 0))), start, end, normal, own,
                           Decimal(str(value(kind, 'extraPersonPrice', 'extra_person_price', 0))))
        for cell in nightly:
            saved = next((r for r in own if r['id'] == own_rule_id(identity, cell['date'])), {})
            booked = [b for b in (bookings or []) if operational(b) and str(value(b, 'roomTypeId', 'room_type_id')) == identity
                      and str(b.get('status', '')).lower().replace('_', '-').replace(' ', '-') not in {'cancelled','canceled','rejected','no-show'}
                      and day(value(b, 'checkIn', 'check_in')) and day(value(b, 'checkOut', 'check_out'))
                      and day(value(b, 'checkIn', 'check_in')) <= date.fromisoformat(cell['date']) < day(value(b, 'checkOut', 'check_out'))]
            cell.update(revision=saved.get('revision', 0), overrideRate=saved.get('adjustmentValue') if saved.get('enabled') else None,
                        bookedRooms=sorted({str(value(b, 'roomNumber', 'room_number')) for b in booked if value(b, 'roomNumber', 'room_number')}),
                        lockedBookings=len(booked) if bookings is not None else None)
        result.append(dict(id=identity, name=value(kind, 'roomName', 'room_name') or kind.get('name') or identity,
                           currency=kind.get('currency') or '', occupancy=normal, days=nightly))
    return result

async def read(name, start):
    start = start.replace(day=1); end=add_months(start,1); db=database(name)
    types, rules, notes, profile = await asyncio.gather(
        rows(db,'room_types'), rows(db,'pricing_rules'),
        rows(db,'hotel_calendar_notes',{'date':{'$gte':start.isoformat(),'$lt':end.isoformat()}}), hotel_profile(name))
    profile=profile or {}; country=country_code(profile.get('country')); public,notice=festivals(country,start,add_months(start,6))
    return dict(contractVersion=VERSION, month=start.strftime('%Y-%m'), country=country, city=profile.get('city',''),
                timezone=profile.get('timezone',''), festivals=public, festivalNotice=notice,
                notes=notes, roomTypes=project_types(types,rules,None,start,end),
                rules=[r for r in rules if operational(r)], bookingPolicy='Saved booking prices are unchanged. Calendar rates apply to new quotes only.')

async def put_revision(collection, key, revision, content, actor):
    previous=await collection.find_one({'_id':key})
    # A lost response may be retried with the same expected revision and exact values.
    if previous and previous.get('revision') == revision+1 and all(previous.get(k)==v for k,v in content.items()): return map_identity(previous)
    if previous and previous.get('revision', 0) != revision:
        raise HTTPException(409,'This date changed. Refresh before saving.')
    doc={**content,'revision':revision+1,'updatedBy':actor,'updatedAt':datetime.now(UTC)}
    if revision == 0:
        try: await collection.insert_one({'_id':key,'createdAt':datetime.now(UTC),**doc})
        except DuplicateKeyError: raise HTTPException(409,'This date changed. Refresh before saving.') from None
    else:
        result=await collection.update_one({'_id':key,'revision':revision},{'$set':doc})
        if not result.matched_count: raise HTTPException(409,'This date changed. Refresh before saving.')
    return map_identity({'_id':key,**doc})

async def save_rate(name, payload, actor):
    from app.repositories.kalp_hotel.room_types import get_by_id
    kind=await get_by_id(name,payload.room_type_id)
    if not kind or kind.is_test or kind.sample_data: raise HTTPException(404,'Operational room type not found.')
    if payload.currency != kind.currency: raise HTTPException(409,'Room currency changed. Refresh before saving.')
    target=payload.date.isoformat(); identity=str(kind.id)
    content=dict(roomTypeId=identity,type='calendar',label=payload.label or f'Calendar · {target}',threshold=0,unit='night',discount=0,
                 enabled=payload.rate is not None,adjustmentMode='fixed_rate',adjustmentValue=float(payload.rate or 0),
                 startDate=target,endDate=target,weekdays=[],priority=1000,minimumOccupancy=1,maximumOccupancy=None)
    content['extraPersonPrice'] = float(payload.extra_person_price) if payload.rate is not None and payload.extra_person_price is not None else None
    item=await put_revision(database(name)['pricing_rules'],own_rule_id(identity,target),payload.revision,content,actor)
    # Deliberately no update to bookings, their baseQuote snapshots, invoices or payments.
    return dict(contractVersion=VERSION,item=item,bookingPricesUnchanged=True)

async def save_note(name, payload, actor):
    content=dict(date=payload.date.isoformat(),title=payload.title,note=payload.note,pinned=payload.pinned,
                 active=payload.active,kind=payload.kind,sourceUrl=str(payload.source_url or ''))
    key=payload.id
    return dict(contractVersion=VERSION,item=await put_revision(database(name)['hotel_calendar_notes'],key,payload.revision,content,actor))


async def day_queries(name, target):
    from app.services.kalp_hotel.mobile_operations import OPERATIONAL, checkin_window, creation_window
    start=target.isoformat(); end=(target+timedelta(days=1)).isoformat()
    base={**OPERATIONAL, 'isEnquiry':{'$ne':True}, 'is_enquiry':{'$ne':True}}
    active={'status':{'$nin':['cancelled','canceled','rejected','no-show','no_show']}}
    stay={'$and':[
        {'$or':[{'checkIn':{'$lt':end}},{'checkIn':{'$exists':False},'check_in':{'$lt':end}}]},
        {'$or':[{'checkOut':{'$gte':end}},{'checkOut':{'$exists':False},'check_out':{'$gte':end}}]}
    ]}
    return {'arrivals':{**base,**active,**checkin_window(start,end)},
            'departures':{**base,**active,**checkin_window(start,end,'check-out')},
            'staying':{**base,**active,**stay},
            'created':{**base,**(await creation_window(name,target))}}


async def day_insights(name, target):
    queries=await day_queries(name,target); collection=database(name)['bookings']
    counts=await asyncio.gather(*(collection.count_documents(q) for q in queries.values()))
    return {'date':target.isoformat(),'counts':dict(zip(queries,counts)),
            'notice':'Staying counts scheduled overnight stays, not current check-in status. New bookings counts records created on this hotel date.'}


def month_projection(docs,start,end,zone,finance):
    """One bounded month snapshot. No payment/guest-document queries per day."""
    items=[]
    for doc in docs:
        if not operational(doc): continue
        created=value(doc,'createdAt','created_at',None)
        if isinstance(created,str):
            try: created=datetime.fromisoformat(created.replace('Z','+00:00'))
            except ValueError: created=None
        if isinstance(created,datetime):
            if not created.tzinfo: created=created.replace(tzinfo=UTC)
            created=created.astimezone(zone).date().isoformat()
        else: created=None
        item={'id':str(doc.get('id') or doc['_id']),'guestName':value(doc,'guestName','guest_name'),
              'roomNumber':value(doc,'roomNumber','room_number'),'roomTypeName':value(doc,'roomTypeName','room_type_name'),
              'checkIn':str(value(doc,'checkIn','check_in') or '')[:10],'checkOut':str(value(doc,'checkOut','check_out') or '')[:10],
              'createdDay':created,'status':str(doc.get('status','')).lower().replace('_','-'),'bookingRef':value(doc,'bookingRef','booking_ref')}
        if finance: item.update(amount=value(doc,'grandTotal','grand_total',None),currency=doc.get('currency'))
        items.append(item)
    days=[]
    for offset in range((end-start).days):
        target=(start+timedelta(days=offset)).isoformat()
        active=[r for r in items if r['status'] not in {'cancelled','canceled','rejected','no-show'}]
        days.append({'date':target,'counts':{'arrivals':sum(r['checkIn']==target for r in active),
                    'departures':sum(r['checkOut']==target for r in active),
                    'staying':sum(bool(r['checkIn'] and r['checkOut'] and r['checkIn']<=target<r['checkOut']) for r in active),
                    'created':sum(r['createdDay']==target for r in items)}})
    return {'items':items,'days':days}


async def booking_month_snapshot(name,start,finance,rooms_allowed):
    from app.services.kalp_hotel.mobile_metrics import timezone
    from app.services.kalp_hotel.mobile_operations import OPERATIONAL
    start=start.replace(day=1);end=add_months(start,1);db=database(name)
    _,zone=await timezone(name)
    lower=datetime.combine(start,datetime.min.time(),zone).astimezone(UTC)
    upper=datetime.combine(end,datetime.min.time(),zone).astimezone(UTC)
    query={**OPERATIONAL,'isEnquiry':{'$ne':True},'is_enquiry':{'$ne':True},'$or':[
        {'$and':[
            {'$or':[{'checkIn':{'$lt':end.isoformat()}},{'checkIn':{'$exists':False},'check_in':{'$lt':end.isoformat()}}]},
            {'$or':[{'checkOut':{'$gte':start.isoformat()}},{'checkOut':{'$exists':False},'check_out':{'$gte':start.isoformat()}}]},
        ]},
        {'createdAt':{'$gte':lower,'$lt':upper}}, {'created_at':{'$gte':lower,'$lt':upper}}]}
    fields=['id','guestName','guest_name','roomNumber','room_number','roomTypeName','room_type_name','checkIn','check_in','checkOut','check_out','createdAt','created_at','status','bookingRef','booking_ref','isTest','is_test','sampleData','sample_data']
    if finance:fields+=['grandTotal','grand_total','currency']
    docs=await db['bookings'].find(query,{k:1 for k in fields}).sort('_id',1).limit(2001).to_list(length=2001)
    result={'contractVersion':'hotel.calendar-month.v1','month':start.strftime('%Y-%m'),'generatedAt':datetime.now(UTC).isoformat(),'complete':len(docs)<=2000}
    if not result['complete']:return result|{'days':[],'items':[],'notice':'This busy month uses date-scoped loading; partial totals are not shown.'}
    result.update(month_projection(docs,start,end,zone,finance))
    if rooms_allowed:
        inventory=await rows(db,'rooms',projection={'roomNumber':1,'room_number':1,'isActive':1,'is_active':1,'status':1,'isTest':1,'sampleData':1,'is_test':1,'sample_data':1})
        result['occupancy']=occupancy_days(inventory,docs,start,end)
    return result


async def day_bookings(name,target,kind,offset,finance):
    query=(await day_queries(name,target))[kind]; collection=database(name)['bookings']; limit=20
    fields=['guestName','guest_name','roomNumber','room_number','roomTypeName','room_type_name',
            'checkIn','check_in','checkOut','check_out','status','bookingRef','booking_ref']
    if finance: fields+=['grandTotal','grand_total','currency']
    total, docs=await asyncio.gather(collection.count_documents(query),
        collection.find(query,{key:1 for key in fields}).sort('_id',1).skip(offset).limit(limit).to_list(length=limit))
    items=[]
    for doc in docs:
        item={'id':str(doc['_id']),'guestName':value(doc,'guestName','guest_name'),
              'roomNumber':value(doc,'roomNumber','room_number'),'roomTypeName':value(doc,'roomTypeName','room_type_name'),
              'checkIn':value(doc,'checkIn','check_in'),'checkOut':value(doc,'checkOut','check_out'),
              'status':doc.get('status',''),'bookingRef':value(doc,'bookingRef','booking_ref')}
        if finance: item.update(amount=value(doc,'grandTotal','grand_total',None),currency=doc.get('currency'))
        items.append(item)
    return {'date':target.isoformat(),'kind':kind,'items':items,'total':total,'offset':offset,'limit':limit,
            'nextOffset':offset+len(items) if offset+len(items)<total else None}


def occupancy_days(rooms,bookings,start,end):
    active=[r for r in rooms if operational(r) and value(r,'isActive','is_active',True)
            and str(r.get('status','')).lower().replace('_','-') not in {'maintenance','out-of-order','closed'}]
    numbers=[str(value(r,'roomNumber','room_number')).strip() for r in active]
    if not numbers or any(not n for n in numbers) or len({n.casefold() for n in numbers})!=len(numbers):
        return {'available':False,'reason':'Room capacity needs review: missing or duplicate active room numbers.','days':[]}
    cells=[]
    for i in range((end-start).days):
        target=start+timedelta(days=i)
        stays=[b for b in bookings if operational(b) and str(b.get('status','')).lower().replace('_','-') not in {'cancelled','canceled','no-show','rejected'}
               and day(value(b,'checkIn','check_in')) and day(value(b,'checkOut','check_out'))
               and day(value(b,'checkIn','check_in'))<=target<day(value(b,'checkOut','check_out'))]
        assigned=[str(value(b,'roomNumber','room_number')).strip() for b in stays if value(b,'roomNumber','room_number')]
        known=len(stays)<=len(numbers) and len(set(assigned))==len(assigned) and all(n in numbers for n in assigned)
        cells.append({'date':target.isoformat(),'available':known,'booked':len(stays) if known else None,'total':len(numbers)})
    return {'available':True,'days':cells,'basis':'Scheduled room-night reservations against current active room capacity; historical capacity is not reconstructed.'}


async def occupancy_month(name,start):
    start=start.replace(day=1);end=add_months(start,1);db=database(name)
    inventory,bookings=await asyncio.gather(rows(db,'rooms',projection={'roomNumber':1,'room_number':1,'isActive':1,'is_active':1,'status':1,'isTest':1,'sampleData':1,'is_test':1,'sample_data':1}),
        rows(db,'bookings',{'$or':[{'checkIn':{'$lt':end.isoformat()},'checkOut':{'$gt':start.isoformat()}},{'check_in':{'$lt':end.isoformat()},'check_out':{'$gt':start.isoformat()}}]},
             {'roomNumber':1,'room_number':1,'checkIn':1,'checkOut':1,'check_in':1,'check_out':1,'status':1,'isTest':1,'is_test':1,'sampleData':1,'sample_data':1,'isEnquiry':1,'is_enquiry':1}))
    return {'month':start.strftime('%Y-%m'),**occupancy_days(inventory,bookings,start,end)}
