"""Recent, permission-filtered updates from persisted Hotel records and receipts.

Reads never create business events or infer delivery/payment from an order status.
Read acknowledgements are isolated by user and the existing property scope.
"""
import asyncio
from datetime import UTC, datetime
from fastapi import HTTPException
from app.db.hotel_scope import property_identity
from app.repositories.kalp_hotel.customers import LEGACY_GUEST
from app.services.kalp_hotel.mobile_operations import database, fingerprint, OPERATIONAL

WINDOW = 200
VISIBLE = {**OPERATIONAL, 'notificationsSuppressed': {'$ne': True}, 'seedBatchId': {'$in': [None, '']}}


def text(value, length=160):
    return str(value or '').strip()[:length]


def timestamp(row):
    value = row.get('updatedAt') or row.get('updated_at') or row.get('createdAt') or row.get('created_at')
    if isinstance(value, str):
        try: value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError: return None
    if not isinstance(value, datetime): return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def card(database_name, kind, record, title, at, **values):
    result = {'kind': kind, 'recordId': text(record, 200), 'title': title,
              'at': at.isoformat() if at else None, **values}
    return {'id': fingerprint([property_identity(database_name), result]), **result}


async def recent(db, collection, query=None, sort='updatedAt'):
    # Both timestamp spellings occur in older records. Merge the two bounded
    # indexes instead of allowing missing camel-case fields to hide recent rows.
    rows = await db[collection].find({**VISIBLE, **(query or {})}).sort([(sort, -1), ('_id', -1)]).limit(WINDOW).to_list(length=WINDOW)
    legacy = await db[collection].find({**VISIBLE, **(query or {}), sort: {'$exists': False}}).sort([('updated_at', -1), ('created_at', -1), ('_id', -1)]).limit(WINDOW).to_list(length=WINDOW)
    return list({str(row['_id']): row for row in rows + legacy}.values())


async def candidates(name, permissions):
    grants = set(permissions or [])
    reservations = 'hotel.reservations.read' in grants
    operations = 'hotel.operations.read' in grants
    finance = reservations and 'hotel.finance.read' in grants
    if not (reservations or operations): raise HTTPException(403, 'Your role cannot read this inbox.')
    db, items = database(name), []
    sources = []
    if reservations: sources += [('bookings', {}), ('hotel_guests', {}), ('customers', LEGACY_GUEST)]
    if operations: sources += [('hotel_service_orders', {})]
    if finance: sources += [('hotel_booking_advances', {}), ('hotel_source_advances', {}), ('hotel_finance_events', {})]
    results = await asyncio.gather(*(recent(db, collection, query, 'createdAt' if collection in {'hotel_guests','customers','hotel_finance_events'} else 'updatedAt') for collection, query in sources))
    known_guests = set()
    for (collection, _), rows in zip(sources, results):
        for row in rows:
            identity, at = str(row['_id']), timestamp(row)
            if collection == 'bookings':
                room = text(row.get('roomNumber', row.get('room_number')))
                if room.lower() in {'null', 'none'}: room = ''
                status = text(row.get('status'))
                if not room and status in {'pending', 'confirmed'}: status = 'pending'
                items.append(card(name, 'booking', identity, 'Booking updated', at,
                    name=text(row.get('guestName', row.get('guest_name'))), room=room,
                    reference=text(row.get('bookingRef', row.get('booking_ref'))), status=status,
                    target={'kind':'booking','id':identity}, paymentSource=['booking',identity] if finance else None))
            elif collection in {'hotel_guests', 'customers'}:
                if identity in known_guests: continue
                known_guests.add(identity)
                created = timestamp({'createdAt':row.get('createdAt') or row.get('created_at')})
                items.append(card(name, 'registration', identity, 'Guest registered', created,
                    name=text(' '.join(filter(None,[text(row.get('firstName',row.get('first_name'))),text(row.get('lastName',row.get('last_name')))]))),
                    status='registered', target={'kind':'guest','id':identity}))
            elif collection == 'hotel_service_orders':
                lines = row.get('lines') or []
                summary = ' · '.join(f"{text(line.get('name'),50)} × {line.get('quantity',1)}" for line in lines[:3])
                if len(lines)>3: summary += f' +{len(lines)-3} more'
                items.append(card(name,'order',identity,summary or 'Service order',at,
                    name=text(row.get('guest')), room=text(row.get('room')), reference=text(row.get('reference')),
                    status=text(row.get('status')), target={'kind':'order','id':identity},
                    paymentSource=['order',identity] if finance else None))
            elif collection in {'hotel_booking_advances','hotel_source_advances'}:
                source = ['booking',identity] if collection=='hotel_booking_advances' else [row.get('sourceKind'),row.get('sourceId')]
                if source[0] in {'kitchen','service'} and not operations: continue
                if not all(source): continue
                for event in (row.get('events') or [])[-1000:]:
                    if event.get('notificationsSuppressed') or event.get('isTest'): continue
                    event_id = text(event.get('id'),200)
                    if not event_id: continue
                    items.append(card(name,'payment',event_id,'Payment received',timestamp(event),
                        amountMinor=event.get('amountMinor'), currency=text(event.get('currency'),3), status='received',
                        reference=text(event.get('reference')), paymentSource=source,
                        target={'kind':'booking' if source[0]=='booking' else 'order' if source[0] in {'kitchen','service'} else 'group','id':source[1]}))
            else:
                # Issuing an invoice allocates advances to the ledger. That is
                # the same receipt, not another payment notification.
                if row.get('bookingAdvanceId') or row.get('advanceId'): continue
                kind = row.get('kind')
                if kind not in {'receipt','refund','credit'}: continue
                items.append(card(name,'payment',identity,{'receipt':'Payment received','refund':'Refund recorded','credit':'Credit recorded'}[kind],at,
                    amountMinor=row.get('amountMinor'),currency=text(row.get('currency'),3),status=kind,
                    reference=text(row.get('invoiceNumber')),paymentSource=['invoice',text(row.get('invoiceId'),200)],
                    target={'kind':'invoice','id':text(row.get('invoiceId'),200)}))
    items.sort(key=lambda item:(item['at'] or '',item['id']),reverse=True)
    return items[:WINDOW]


async def enrich(name, items):
    from app.services.kalp_hotel.payment_policy import read as booking_payment
    from app.services.kalp_hotel.source_advances import read as source_payment
    from app.services.kalp_hotel.finance_ledger import read as invoice_payment
    semaphore, tasks = asyncio.Semaphore(4), {}
    async def read(source):
        kind, identity = source
        async with semaphore:
            try:
                if kind=='booking': return await booking_payment(name,identity)
                if kind=='invoice': return (await invoice_payment(name,identity))['summary']
                if kind=='order':
                    row=await database(name)['hotel_service_orders'].find_one({'_id':identity,**VISIBLE})
                    kinds=set(line['kind'] for line in (row or {}).get('lines',[]))
                    states=[await source_payment(name,k,identity) for k in sorted(kinds)]
                    if not states: return None
                    return {'status':'paid' if all(s['status']=='paid' for s in states) else 'partially_paid' if any(s.get('receivedMinor',0)>0 for s in states) else 'unpaid',
                            'chargeMinor':sum(s['chargeMinor'] for s in states),'currency':states[0]['currency']}
                return await source_payment(name,kind,identity)
            except HTTPException as error:
                if error.status_code in {403,404,409,422,503}: return None
                raise
    for item in items:
        source=item.get('paymentSource')
        if source and tuple(source) not in tasks: tasks[tuple(source)]=asyncio.create_task(read(source))
    if tasks: await asyncio.gather(*tasks.values())
    for item in items:
        source=item.pop('paymentSource',None)
        if not source: continue
        value=tasks[tuple(source)].result()
        item['paymentStatus'] = (value or {}).get('status','unavailable')
        if value and item['kind']!='payment':
            item.update(amountMinor=value.get('chargeMinor',value.get('payableMinor')),currency=value.get('currency'))
        if value and item['kind']=='payment':
            # Context is read in the same property; private contacts and proofs
            # are never copied into an inbox card.
            if source[0]=='booking':
                from app.services.kalp_hotel.mobile_operations import booking
                stay=await booking(name,source[1])
                item.update(name=text(stay.guest_name),room=text(stay.room_number))
            elif source[0] in {'kitchen','service'}:
                order=await database(name)['hotel_service_orders'].find_one({'_id':source[1],**VISIBLE})
                if order: item.update(name=text(order.get('guest')),room=text(order.get('room')))


async def feed(name, actor, permissions, offset=0, limit=20, kind='', unread_only=False, summary_only=False):
    items=await candidates(name,permissions)
    reads=await database(name)['hotel_notification_reads'].find({'actor':actor,'eventKey':{'$in':[item['id'] for item in items]}}).limit(WINDOW).to_list(length=WINDOW)
    seen={row['eventKey'] for row in reads}
    for item in items: item['read']=item['id'] in seen
    matching=[item for item in items if (not kind or item['kind']==kind) and (not unread_only or not item['read'])]
    selected=[] if summary_only else matching[offset:offset+limit]
    if selected:
        await enrich(name,selected)
    return {'items':selected,'unreadCount':sum(not item['read'] for item in items),'total':len(matching),
            'nextOffset':offset+limit if offset+limit<len(matching) else None,'windowLimit':WINDOW,'refreshSeconds':30}


async def mark_read(name, actor, permissions, keys):
    allowed={item['id'] for item in await candidates(name,permissions)}
    if not set(keys)<=allowed: raise HTTPException(409,'These updates changed or are unavailable. Refresh your inbox.')
    db=database(name)
    for key in set(keys):
        identity=fingerprint([property_identity(name),actor,key])
        await db['hotel_notification_reads'].update_one({'_id':identity},{'$setOnInsert':{'actor':actor,'eventKey':key,'readAt':datetime.now(UTC)}},upsert=True)
    return {'read':list(dict.fromkeys(keys))}
