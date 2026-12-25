"""Property-scoped mobile projections and small commands over Hotel records.

No stored demo fallback, inferred payments or invoice creation on reads.
Company records extend the existing business CRM contact entity with an explicit
organization discriminator; they are not users, tenants or memberships.
"""
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4
import json
import re
from bson import ObjectId
from fastapi import HTTPException
from app.services.kalp_hotel.business_compatibility import command_identity
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database, property_identity
from app.models.kalp_hotel.bookings import KalpHotelBooking
from app.repositories.kalp_hotel import bookings, customers
from app.repositories.kalp_hotel.compatibility import map_identity, identity_filter
from app.services.kalp_hotel.inventory_lock import inventory_lock

OPERATIONAL = {key: {'$ne': True} for key in ('isTest', 'is_test', 'sampleData', 'sample_data')}


def database(name):
    return get_hotel_database(get_settings(), database_name=name)


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def public(doc):
    return {'id': str(doc['_id']), **{k: v for k, v in doc.items() if k not in {'_id', '_property_id', 'requestFingerprint', 'mutationKey', 'mutationHash', 'audit'}}}


async def page(collection, query, offset=0, limit=20, sort='updatedAt'):
    total = await collection.count_documents(query)
    rows = await collection.find(query).sort([(sort, -1), ('_id', 1)]).skip(offset).limit(limit).to_list(length=limit)
    return {'items': [public(row) for row in rows], 'total': total, 'offset': offset, 'limit': limit,
            'nextOffset': offset + len(rows) if offset + len(rows) < total else None}


def search_query(search, fields):
    return {'$or': [{field: {'$regex': re.escape(search.strip()), '$options': 'i'}} for field in fields]} if search.strip() else {}


async def creation_window(name, target):
    from app.services.kalp_hotel.mobile_metrics import timezone
    _, zone = await timezone(name)
    lower = datetime.combine(target,time.min,zone).astimezone(UTC)
    upper = datetime.combine(target+timedelta(days=1),time.min,zone).astimezone(UTC)
    return {'$or':[{'createdAt':{'$gte':lower,'$lt':upper}},
                   {'createdAt':{'$exists':False},'created_at':{'$gte':lower,'$lt':upper}}]}


def checkin_window(start, end, basis='check-in'):
    window = {'$gte': start, '$lt': end}
    primary, legacy = ('checkOut', 'check_out') if basis == 'check-out' else ('checkIn', 'check_in')
    return {'$or': [{primary: window}, {primary: {'$exists': False}, legacy: window}]}


def month_window(month):
    try:
        start = date.fromisoformat(month + '-01')
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return start, end
    except (ValueError, OverflowError):
        raise HTTPException(422, 'Choose a valid calendar month.') from None


async def booking_query(name, search='', status='', guest_id='', source_id='', created_day=None, checkin_day=None, checkin_month=None, *, date_basis='check-in', movement='', group_id='', attention=''):
    query = dict(OPERATIONAL)
    conditions = [search_query(search, ('guestName', 'guest_name', 'guestPhone', 'guest_phone', 'roomNumber', 'bookingRef', 'booking_ref'))]
    valid_number = {'$exists': True, '$nin': [None, '', 'null', 'none']}
    assigned = {'$or': [{'roomNumber': valid_number}, {'roomNumber': {'$exists': False}, 'room_number': valid_number}]}
    missing_number = {'$in': [None, '', 'null', 'none']}
    unassigned = {'$or': [{'roomNumber': {'$exists': True, **missing_number}}, {'roomNumber': {'$exists': False}, 'room_number': missing_number}]}
    if status == 'upcoming':
        from app.services.kalp_hotel.mobile_metrics import timezone
        _, zone = await timezone(name)
        query.update(status={'$in':['pending','confirmed']}, isEnquiry={'$ne':True}, is_enquiry={'$ne':True})
        start = datetime.now(zone).date().isoformat()
        conditions.append({'$or':[{'checkIn':{'$gte':start}}, {'checkIn':{'$exists':False},'check_in':{'$gte':start}}]})
    elif status == 'pending':
        conditions.append({'$or': [{'status': 'pending'}, {'status': 'confirmed', **unassigned}]})
    elif status == 'confirmed':
        query['status'] = status
        conditions.append(assigned)
    elif status in {'checked_in', 'checked_out'}:
        query['status'] = {'$in': [status, status.replace('_', '-')]}
    elif status:
        query['status'] = status
    if search.strip(): conditions[0]['$or'].append({'$expr': {'$regexMatch': {'input': {'$convert': {'input': '$roomNumber', 'to': 'string', 'onError': '', 'onNull': ''}}, 'regex': re.escape(search.strip()), 'options': 'i'}}})
    if attention == 'registration':
        from app.services.kalp_hotel.mobile_metrics import timezone
        from app.services.kalp_hotel.registration_attention import registration_attention_ids
        _, zone = await timezone(name)
        ids = await registration_attention_ids(database(name), datetime.now(zone).date(), OPERATIONAL)
        conditions.append({'_id': {'$in': ids}})
    if guest_id: conditions.append({'$or': [{'customerId': guest_id}, {'customer_id': guest_id}, {'coGuests.customerId': guest_id}]})
    if source_id: conditions.append({'$or': [{'bookingSourceId': source_id}, {'booking_source_id': source_id}]})
    if group_id: conditions.append({'$or': [{'groupId': group_id}, {'groupId': {'$exists': False}, 'group_id': group_id}]})
    if movement:
        states = ['confirmed','checked_in','checked-in'] + (['checked_out','checked-out'] if movement == 'departures' else [])
        conditions.append({'status': {'$in': states}})
    if created_day: conditions.append(await creation_window(name,created_day))
    if checkin_day or checkin_month:
        # Enquiries do not represent scheduled check-ins.
        query.update(isEnquiry={'$ne':True}, is_enquiry={'$ne':True})
        if checkin_day:
            try: end = checkin_day + timedelta(days=1)
            except OverflowError: raise HTTPException(422, 'Choose a valid check-in date.') from None
            conditions.append(checkin_window(checkin_day.isoformat(), end.isoformat(), date_basis))
        else:
            start, end = month_window(checkin_month)
            conditions.append(checkin_window(start.isoformat(), end.isoformat(), date_basis))
    query['$and'] = conditions
    return query


async def booking_month(name, month, search='', status='', source_id='', *, date_basis='check-in', movement='', group_id='', attention=''):
    start, end = month_window(month)
    query = await booking_query(name, search, status, source_id=source_id, checkin_month=month, date_basis=date_basis, movement=movement, group_id=group_id, attention=attention)
    counts = {(start+timedelta(days=index)).isoformat():0 for index in range((end-start).days)}
    # Project only dates and stream every matching record, independent of list pagination.
    primary, legacy = ('checkOut', 'check_out') if date_basis == 'check-out' else ('checkIn', 'check_in')
    async for row in database(name)['bookings'].find(query, {primary:1,legacy:1,'_id':0}):
        day = str(row.get(primary,row.get(legacy)) or '')[:10]
        if day in counts: counts[day] += 1
    return {**({'appliedAttention': attention} if attention else {}), 'month':month,'basis':date_basis,'total':sum(counts.values()),
        'days':[{'date':day,'count':count} for day,count in counts.items()]}


async def booking_page(name, search='', status='', offset=0, limit=20, guest_id='', source_id='', finance=False, created_day=None, checkin_day=None, checkin_month=None, *, date_basis='check-in', movement='', group_id='', attention=''):
    query = await booking_query(name, search, status, guest_id, source_id, created_day, checkin_day, checkin_month, date_basis=date_basis, movement=movement, group_id=group_id, attention=attention)
    result = await page(database(name)['bookings'], query, offset, limit, 'createdAt' if created_day else 'checkOut' if date_basis == 'check-out' else 'checkIn')
    result['items'] = [KalpHotelBooking(**row).model_dump(mode='json', exclude={'primary_aadhar_no', 'primary_aadhar_file_url', 'special_requests', 'pin'}) for row in result['items']]
    from app.services.kalp_hotel.booking_edit import pending_without_room
    result['items'] = [pending_without_room(row) for row in result['items']]
    from app.services.kalp_hotel.reservation_status import booking_rows
    result['items'] = await booking_rows(name, result['items'])
    for row in result['items']:
        row['co_guests'] = [{'customerId': g.get('customerId') or g.get('customer_id'), 'kind': g.get('kind')} for g in row.get('co_guests') or []]
    if finance:
        import asyncio
        from app.services.kalp_hotel.payment_policy import read as payment_state
        from app.services.kalp_hotel.booking_finance_display import project, unavailable
        ids=[str(row['id']) for row in result['items']]
        orders_by_booking: dict[str, list[dict]] | None = None
        if ids:
            all_orders=await database(name)['hotel_service_orders'].find({'bookingId':{'$in':ids},'status':{'$ne':'cancelled'}}).limit(5001).to_list(length=5001)
            if len(all_orders)<=5000:
                orders_by_booking={bid:[] for bid in ids}
                for order in all_orders:
                    bid=str(order.get('bookingId') or '')
                    if bid in orders_by_booking:
                        orders_by_booking[bid].append(order)
        semaphore=asyncio.Semaphore(20)
        async def attach(row):
            if row.get('is_enquiry'): return
            bid=str(row['id'])
            async with semaphore:
                try:
                    prefetched=orders_by_booking.get(bid) if orders_by_booking is not None else None
                    state=await payment_state(name,bid,prefetched_orders=prefetched)
                    row['paymentSummary']={key:state[key] for key in ('status','currency','chargeMinor','receivedMinor','balanceMinor','canCheckout')}
                    row['bookingFinanceDisplay']=project(state)
                except HTTPException:
                    row['paymentSummary']={'status':'unavailable'}
                    row['bookingFinanceDisplay']=unavailable()
        await asyncio.gather(*(attach(row) for row in result['items']))
        documents=await database(name)['hotel_invoices'].find({'status':{'$in':['issued','proforma']},'$or':[{'bookingId':{'$in':ids}},{'bookingIds':{'$in':ids}}]}).limit(1001).to_list(length=1001)
        linked_ids={bid for doc in documents for bid in (doc.get('bookingIds') or [doc.get('bookingId')])}
        for row in result['items']:row['hasInvoice']=str(row['id']) in linked_ids

    if attention:
        result['appliedAttention'] = attention
    return result


async def booking(name, identity):
    result = await bookings.get_by_id(name, identity)
    if not result: raise HTTPException(404, 'Booking not found in this business.')
    return result


async def summary(name, day, permissions):
    db = database(name)
    from zoneinfo import ZoneInfo
    from app.services.kalp_hotel import hotel_settings
    config = await hotel_settings.get_first(name)
    configured_timezone = (config or {}).get('timezone')
    timezone = configured_timezone or 'UTC'
    try: zone = ZoneInfo(timezone)
    except (ValueError, TypeError, KeyError):
        raise hotel_settings.invalid_timezone() from None
    day = day or datetime.now(zone).date()
    result = {'date': day.isoformat(), 'timezone': timezone, 'timezoneConfigured': bool(configured_timezone), 'generatedAt': datetime.now(UTC), 'metrics': {}}
    if not configured_timezone:
        result['configurationIssues'] = [hotel_settings.timezone_issue(
            'HOTEL_TIMEZONE_REQUIRED', 'missing_configuration',
            'Save the business timezone before relying on daily Hotel figures. This compatibility view uses UTC.',
            'Choose the timezone in Business Profile and reload Hotel.',
        )]
    metrics = result['metrics']
    if 'hotel.reservations.read' in permissions:
        metrics['bookingsCreated'] = await db['bookings'].count_documents({**OPERATIONAL, **(await creation_window(name,day))})
        for key, extra in [('arrivals', {'$or': [{'checkIn': {'$regex': '^'+day.isoformat()}}, {'check_in': {'$regex': '^'+day.isoformat()}}], 'status': {'$in': ['confirmed', 'checked_in', 'checked-in']}}),
                           ('departures', {'$or': [{'checkOut': {'$regex': '^'+day.isoformat()}}, {'check_out': {'$regex': '^'+day.isoformat()}}], 'status': {'$in': ['confirmed', 'checked_in', 'checked_out', 'checked-in', 'checked-out']}}),
                           ('inHouse', {'status': {'$in': ['checked_in', 'checked-in']}})]:
            metrics[key] = await db['bookings'].count_documents({**OPERATIONAL, **extra})
        from app.services.kalp_hotel.registration_attention import registration_attention_ids
        try:
            metrics['pendingRegistration'] = len(await registration_attention_ids(db, day, OPERATIONAL))
            result['attention'] = {'contractVersion': 'hotel.attention.v1', 'available': True, 'asOfDay': day.isoformat()}
        except HTTPException as exc:
            if exc.status_code != 503: raise
            result['attention'] = {'contractVersion': 'hotel.attention.v1', 'available': False, 'asOfDay': day.isoformat()}
    if 'hotel.rooms.read' in permissions:
        metrics['rooms'] = await db['rooms'].count_documents({**OPERATIONAL, 'isActive': {'$ne': False}})
        metrics['maintenance'] = await db['rooms'].count_documents({**OPERATIONAL, 'status': 'maintenance'})
    if 'hotel.operations.read' in permissions:
        metrics['openOrders'] = await db['hotel_service_orders'].count_documents({'status': {'$in': ['open', 'in_progress']}})
    from app.services.kalp_hotel import mobile_metrics
    result['propertyId'] = None
    if {'hotel.reservations.read','hotel.rooms.read'}.issubset(permissions):
        result['occupancy'] = await mobile_metrics.occupancy(name, day, zone)
    if 'hotel.finance.read' in permissions:
        try: result['receipts'] = await mobile_metrics.receipts(name, day, day+timedelta(days=1))
        except HTTPException as exc:
            if exc.status_code not in {409,422}: raise
            result['receipts'] = {'available':False,'reason':str(exc.detail)}
    return result


async def save_versioned(name, collection, identity, payload, actor, discriminator=None):
    db = database(name)
    async with inventory_lock(name):
        old = await db[collection].find_one({'_id': identity, **(discriminator or {})})
        if not old and await db[collection].find_one({'_id': identity}): raise HTTPException(409, 'This identity belongs to another record type.')
        if payload['revision'] != (old or {}).get('revision', 0): raise HTTPException(409, 'This record changed. Reload before saving.')
        record = {**payload, **(discriminator or {}), 'revision': payload['revision'] + 1,
                  'updatedAt': datetime.now(UTC), 'updatedBy': actor}
        if old:
            await db[collection].update_one({'_id': identity, 'revision': old.get('revision', 0)}, {'$set': record})
        else:
            if not re.fullmatch(r'mobile-[A-Za-z0-9_-]{8,100}', identity): raise HTTPException(422, 'Use a new record identifier.')
            await db[collection].insert_one({'_id': identity, **record, 'createdAt': datetime.now(UTC), 'createdBy': actor})
        return public(await db[collection].find_one({'_id': identity}))


async def company(name, identity):
    from app.services.kalp_hotel.business_features import require_enabled
    await require_enabled(name, 'companies')
    row = await database(name)['business_crm_contacts'].find_one({'_id': identity, 'recordType': 'organization'})
    if not row: raise HTTPException(404, 'Company not found in this business.')
    return public(row)


async def bill_to(name, identity):
    stay = await booking(name, identity)
    raw = await database(name)['bookings'].find_one(await identity_filter(database(name)['bookings'], identity))
    return (raw or {}).get('billingRecipient') or {'kind': 'guest', 'revision': 0, 'name': stay.guest_name}


async def save_bill_to(name, identity, payload, actor):
    async with inventory_lock(name):
        await booking(name, identity)
        db = database(name)
        issued = await db['hotel_invoices'].find_one({'status': 'issued', '$or': [{'_id': identity}, {'bookingIds': identity}, {'bookingId': identity}]})
        if issued: raise HTTPException(409, 'An issued invoice already preserves this bill-to identity. Its history cannot be rewritten.')
        old = await bill_to(name, identity)
        if payload['revision'] != old.get('revision', 0): raise HTTPException(409, 'Billing recipient changed. Reload before saving.')
        chosen = await company(name, payload['companyId']) if payload['kind'] == 'company' and payload.get('companyId') else None
        if payload['kind'] == 'company' and (not chosen or not chosen['active']): raise HTTPException(422, 'Choose an active company.')
        value = {**payload, 'revision': payload['revision'] + 1, 'companySnapshot': chosen, 'updatedAt': datetime.now(UTC), 'updatedBy': actor}
        await db['bookings'].update_one(await identity_filter(db['bookings'], identity), {'$set': {'billingRecipient': value}})
        return value


async def quote_order(name, payload):
    stay = await booking(name, payload['bookingId'])
    if stay.is_test or getattr(stay,'sample_data',False): raise HTTPException(422, 'Choose an operational stay; sample bookings cannot create billable orders.')
    if stay.status not in {'confirmed', 'checked_in', 'checked-in'}: raise HTTPException(409, 'Choose a confirmed or checked-in stay.')
    if len({row['itemId'] for row in payload['lines']}) != len(payload['lines']): raise HTTPException(422, 'Combine duplicate order items.')
    lines = []
    for row in payload['lines']:
        item = await database(name)['hotel_service_catalog'].find_one({'_id': row['itemId'], 'active': True})
        if not item: raise HTTPException(409, 'An item is unavailable. Reload the menu.')
        if item['currency'] != stay.currency: raise HTTPException(422, 'Order currency must match the booking.')
        lines.append({'itemId': str(item['_id']), 'name': item['name'], 'kind': item['kind'], 'unit': item['unit'],
                      'quantity': row['quantity'], 'rateMinor': item['rateMinor'], 'amountMinor': row['quantity'] * item['rateMinor']})
    value = {'bookingId': str(stay.id), 'guest': stay.guest_name, 'room': str(stay.room_number or ''),
             'currency': stay.currency, 'lines': lines, 'subtotalMinor': sum(row['amountMinor'] for row in lines),
             'notes': payload['notes'], 'basis': 'Configured item prices. Invoice tax and settlement are separate.'}
    return {**value, 'quoteHash': fingerprint(value)}


async def create_order(name, payload, actor):
    identity = await command_identity(database(name), 'hotel_service_orders', lambda scope: fingerprint([scope, 'service-order', payload['requestKey']]))
    signature = fingerprint(payload)
    async with inventory_lock(name):
        db = database(name)
        old = await db['hotel_service_orders'].find_one({'_id': identity})
        if old:
            if old['requestFingerprint'] != signature: raise HTTPException(409, 'Request key was used for another order.')
            return public(old)
        quote = await quote_order(name, payload)
        if quote['quoteHash'] != payload['quoteHash']: raise HTTPException(409, 'Order prices changed. Review a fresh quote.')
        from app.services.kalp_hotel.order_numbering import next_reference
        reference = await next_reference(db, quote['lines'], identity)
        record = {'_id': identity, **quote, 'reference': reference, 'status': 'open', 'revision': 1,
                  'createdAt': datetime.now(UTC), 'updatedAt': datetime.now(UTC), 'createdBy': actor,
                  'requestFingerprint': signature, 'history': [{'status': 'open', 'actorId': actor, 'at': datetime.now(UTC)}]}
        await db['hotel_service_orders'].insert_one(record)
        return public(record)


async def order_status(name, identity, payload, actor):
    async with inventory_lock(name):
        col = database(name)['hotel_service_orders']
        old = await col.find_one({'_id': identity})
        if not old: raise HTTPException(404, 'Order not found in this business.')
        if old['revision'] != payload['revision']: raise HTTPException(409, 'Order changed. Reload before updating.')
        if old['status'] == payload['status']: return public(old)
        allowed = {'open': {'in_progress', 'cancelled'}, 'in_progress': {'done', 'cancelled'}, 'done': set(), 'cancelled': set()}
        if payload['status'] not in allowed[old['status']]: raise HTTPException(409, 'This order cannot move to that status.')
        if payload['status']=='cancelled':
            ids=['order-'+kind+'-'+identity for kind in ('kitchen','service')]
            if await database(name)['hotel_source_advances'].find_one({'_id':{'$in':ids},'events.0':{'$exists':True}}) or await database(name)['hotel_invoices'].find_one({'_id':{'$in':ids},'status':'issued'}):
                raise HTTPException(409, 'This order has financial history. Use the invoice correction/refund workflow before cancellation.')
        await col.update_one({'_id': identity, 'revision': payload['revision']}, {'$set': {'status': payload['status'], 'updatedAt': datetime.now(UTC)},
            '$inc': {'revision': 1}, '$push': {'history': {'status': payload['status'], 'actorId': actor, 'at': datetime.now(UTC)}}})
        return public(await col.find_one({'_id': identity}))
