"""Previewed, atomic room removal/reassignment; financial history is never cascaded."""
import asyncio
from datetime import datetime, UTC
from fastapi import HTTPException
from app.repositories.kalp_hotel import catalog_state as store
from app.repositories.kalp_hotel.compatibility import identity_filter, map_identity
from app.services.kalp_hotel.inventory_calendar import value, operational, day, validate_room_assignment
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.transaction_support import require_transactions

VERSION = 'hotel.room-removal.v1'
TERMINAL = {'cancelled','canceled','checked-out','completed','no-show','rejected'}

def identity(row): return str(map_identity(row)['id'])
def status(row): return str(row.get('status','pending')).lower().replace('_','-')

async def bounded(db,collection,query):
    rows=await db[collection].find(query).sort('_id',1).limit(501).to_list(length=501)
    if len(rows)>500: raise HTTPException(409,'Too many linked records. Review this room in smaller booking groups before removing it.')
    return rows

async def plan(name,room_id,action='inactive',target_id=None):
    db=store.database(name)
    room=await db['rooms'].find_one(await identity_filter(db['rooms'],room_id))
    if not room: raise HTTPException(404,'Room not found. Refresh inventory.')
    number=str(value(room,'roomNumber','room_number')).strip()
    numbers=[number]+([int(number)] if number.isdigit() else [])
    aliases=list({room_id,str(room['_id']),identity(room)})
    link={'$or':[{'roomId':{'$in':aliases}},{'room_id':{'$in':aliases}}, {'roomNumber':{'$in':numbers}},{'room_number':{'$in':numbers}},{'room':{'$in':numbers}}]}
    bookings=await bounded(db,'bookings',link)
    booking_ids=list({key for row in bookings for key in [identity(row),str(row['_id'])]})
    invoice_link={'$or':[{'bookingId':{'$in':booking_ids}},{'bookingIds':{'$in':booking_ids}},{'_id':{'$in':booking_ids}},
        {'snapshot.invoice.items.room':{'$in':numbers}},{'data.invoice.items.room':{'$in':numbers}}]}
    invoices=await bounded(db,'hotel_invoices',invoice_link)
    collections=('hotel_service_orders','housekeeping','maintenance','pricing','hotel_room_blocks','hotel_finance_events','hotel_booking_advances','hotel_invoice_claims','hotel_coupon_redemptions')
    query={'$or':link['$or']+[{'bookingId':{'$in':booking_ids}},{'booking_id':{'$in':booking_ids}},{'bookingIds':{'$in':booking_ids}},{'_id':{'$in':booking_ids}}]}
    linked=await asyncio.gather(*(bounded(db,c,query) for c in collections))
    records={c:r for c,r in zip(collections,linked) if r}
    inventory=await bounded(db,'rooms',{})
    duplicates=[r for r in inventory if str(value(r,'roomNumber','room_number')).strip().casefold()==number.casefold()]
    protected=[r for r in bookings if value(r,'groupId','group_id') or r.get('portalCustomerId') or value(r,'couponCode','coupon_code') or status(r) in {'checked-in','checked-out','completed'}]
    delete_reasons=[]
    if invoices:delete_reasons.append('Linked invoices retain their history. Resolve them through invoice cancellation/reconciliation.')
    if records:delete_reasons.append('Linked operational or payment records must be resolved before permanent deletion.')
    if protected:delete_reasons.append('Checked-in, completed, group, website or coupon bookings cannot be deleted through room removal.')
    if len(duplicates)!=1:delete_reasons.append('This room number has multiple identities. Reconcile the duplicate records first.')
    from app.services.kalp_hotel.mobile_metrics import timezone
    _,zone=await timezone(name)
    today=datetime.now(zone).date()
    moving=[r for r in bookings if operational(r) and status(r) not in TERMINAL
            and (status(r)=='checked-in' or not day(value(r,'checkOut','check_out')) or day(value(r,'checkOut','check_out'))>today)]
    kind=str(value(room,'roomTypeId','room_type_id'))
    targets=[r for r in inventory if identity(r)!=identity(room) and operational(r) and value(r,'isActive','is_active',True)
             and str(value(r,'roomTypeId','room_type_id'))==kind and str(r.get('status','')).lower() not in {'maintenance','blocked','out-of-service','out-of-order'}]
    targets=[r for r in targets if sum(str(value(x,'roomNumber','room_number')).strip().casefold()==str(value(r,'roomNumber','room_number')).strip().casefold() for x in inventory)==1]
    transfer_reason=''
    if not moving:transfer_reason='There are no upcoming or in-house bookings to transfer. Past stays retain their original room.'
    elif len(duplicates)!=1:transfer_reason='Reconcile the duplicate source room number before transferring bookings.'
    elif any(value(r,'groupId','group_id') for r in moving):transfer_reason='Move group allocations through their group reservation to preserve its shared quote.'
    target=next((r for r in targets if identity(r)==target_id),None)
    candidate_bookings=[]
    if action=='transfer' and not transfer_reason:
        if not target:transfer_reason='Choose an active room of the same room type. Prices remain unchanged.'
        else:
            # Validate the entire proposed batch, including overlaps between moved bookings.
            all_bookings=await bounded(db,'bookings',{'status':{'$nin':list(TERMINAL)+['checked_out','no_show']}})
            moving_ids={identity(r) for r in moving}
            proposed=[r for r in all_bookings if identity(r) not in moving_ids]
            rt=await db['room_types'].find_one(await identity_filter(db['room_types'],kind))
            capacity=value(target,'maxOccupancyOverride','max_occupancy_override',None) or value(rt or {},'maxOccupancy','max_occupancy',0)
            for booking in moving:
                changed=booking|{'roomNumber':str(value(target,'roomNumber','room_number')),'room_number':str(value(target,'roomNumber','room_number')),'roomId':identity(target),'room_id':identity(target)}
                try:
                    if int(booking.get('adults',1))+int(booking.get('children',0))>capacity:raise HTTPException(409,'The target room cannot accommodate every linked booking.')
                    validate_room_assignment(changed,inventory,proposed)
                except HTTPException as error:
                    transfer_reason=str(error.detail);break
                proposed.append(changed);candidate_bookings.append(changed)
    manifest={'room':room,'bookings':bookings,'invoices':invoices,'records':records,'target':target,'moving':candidate_bookings}
    public={'contractVersion':VERSION,'room':{'id':identity(room),'number':number},'action':action,
        'previewHash':store.digest([name,action,manifest]),
        'bookings':[{'id':identity(r),'reference':value(r,'bookingRef','booking_ref') or 'Booking','guestName':value(r,'guestName','guest_name'),
            'checkIn':value(r,'checkIn','check_in'),'checkOut':value(r,'checkOut','check_out'),'status':status(r), 'willTransfer':r in moving} for r in bookings],
        'invoices':[{'id':identity(r),'number':r.get('invoiceNumber') or r.get('number') or 'Invoice','status':r.get('status','')} for r in invoices],
        'otherLinks':[{'kind':k,'count':len(v)} for k,v in records.items()],
        'targets':[{'id':identity(r),'number':str(value(r,'roomNumber','room_number'))} for r in targets],
        'deleteAllowed':not delete_reasons,'deleteReasons':delete_reasons,
        'transferAllowed':bool(moving) and not transfer_reason,'transferReason':transfer_reason,
        'transferCount':len(moving),'deleteBookingCount':len(bookings),
        'outcome':'deleted' if action=='delete' else 'inactive'}
    return public,manifest

async def execute(name,room_id,payload,actor):
    db=store.database(name);key=store.identity(name,'room-removal:'+actor+':'+payload.request_key)
    signature=store.digest([room_id,payload.model_dump()])
    async with inventory_lock(name):
        receipt=await db['hotel_command_receipts'].find_one({'_id':key})
        if receipt:
            if receipt['signature']!=signature:raise HTTPException(409,'This confirmation belongs to another room action.')
            return receipt['result']
        preview,manifest=await plan(name,room_id,payload.action,payload.target_room_id)
        if preview['previewHash']!=payload.preview_hash:raise HTTPException(409,'Linked records changed. Review a fresh confirmation.')
        if payload.action=='delete' and not preview['deleteAllowed']:raise HTTPException(409,' '.join(preview['deleteReasons']))
        if payload.action=='transfer' and not preview['transferAllowed']:raise HTTPException(409,preview['transferReason'])
        await require_transactions(db)
        now=datetime.now(UTC)
        async with await db.client.start_session() as tx:
            async with tx.start_transaction():
                for collection,rows in {'rooms':[manifest['room']]+([manifest['target']] if manifest['target'] else []),'bookings':manifest['bookings'],'hotel_invoices':manifest['invoices'],**manifest['records']}.items():
                    for row in rows:
                        if await db[collection].find_one({'_id':row['_id']},session=tx)!=row:raise HTTPException(409,'A linked record changed. Review a fresh confirmation.')
                if payload.action=='delete':
                    for row in manifest['bookings']:await db['bookings'].delete_one({'_id':row['_id']},session=tx)
                    await db['rooms'].delete_one({'_id':manifest['room']['_id']},session=tx)
                else:
                    for row in manifest['moving'] if payload.action=='transfer' else []:
                        await db['bookings'].update_one({'_id':row['_id']},{'$set':{k:row[k] for k in ('roomNumber','room_number','roomId','room_id')}|{'updatedAt':now}},session=tx)
                    await db['rooms'].update_one({'_id':manifest['room']['_id']},{'$set':{'isActive':False,'is_active':False,'updatedAt':now}},session=tx)
                result={'contractVersion':VERSION,'id':room_id,'outcome':preview['outcome'],'deletedBookings':len(manifest['bookings']) if payload.action=='delete' else 0,'transferredBookings':len(manifest['moving']) if payload.action=='transfer' else 0,'invoiceHistoryPreserved':True}
                await db['hotel_command_receipts'].insert_one({'_id':key,'signature':signature,'result':result,'actorId':actor,'createdAt':now},session=tx)
                await db['audit_events'].insert_one({'action':'hotel.room.'+payload.action,'actorId':actor,'roomId':room_id,'bookingIds':[identity(r) for r in manifest['bookings']],'targetRoomId':payload.target_room_id,'receiptId':key,'createdAt':now},session=tx)
        return result
