"""Atomic group reservations keep ordinary per-room booking inventory intact."""
from datetime import datetime, UTC
from decimal import Decimal
from hashlib import sha256
import json
from uuid import uuid5, NAMESPACE_URL
from app.db.hotel_scope import property_identity
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.models.kalp_hotel.bookings import KalpHotelBooking
from app.repositories.kalp_hotel import bookings, rooms, room_types, meal_plans, customers
from app.repositories.kalp_hotel.compatibility import storage_fields
from app.repositories.kalp_hotel.booking_sources import validate_selection
from app.services.kalp_hotel.base_quote import quote as room_quote
from app.services.kalp_hotel.booking_guests import validate_guests
from app.services.kalp_hotel.room_attributes import ensure_capacity, validate_capacity_availability
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.transaction_support import require_transactions
from app.services.kalp_hotel.inventory_calendar import calendar_rows, validate_room_assignment


def database(name):
    return get_runtime_motor_database(get_settings(), database_name=name)


def fingerprint(value):
    return sha256(json.dumps(value,sort_keys=True,default=str,separators=(',',':')).encode()).hexdigest()


def group_id(db_name, request_key):
    return str(uuid5(NAMESPACE_URL, f'{property_identity(db_name)}:group:{request_key}'))


def public(doc):
    return {key:value for key,value in doc.items() if key!='_id'} if doc else None


async def read(db_name, identity):
    doc=await database(db_name)['hotel_reservation_groups'].find_one({'_id':identity})
    if not doc: raise HTTPException(404,'Reservation group not found in this hotel.')
    return public(doc)


async def list_all(db_name):
    rows=await database(db_name)['hotel_reservation_groups'].find().sort('updatedAt',-1).limit(1001).to_list(length=1001)
    if len(rows)>1000: raise HTTPException(409,'Group list exceeds the supported limit. Narrow the Hotel dataset before continuing.')
    return [public(row) for row in rows]


async def plan(db_name,payload,identity=None,*,pricing_only=False):
    from app.services.kalp_hotel.business_compatibility import command_identity
    db=database(db_name);identity=identity or await command_identity(db,'hotel_reservation_groups',lambda scope:str(uuid5(NAMESPACE_URL,f'{scope}:group:{payload.request_key}')))
    existing=await db['hotel_reservation_groups'].find_one({'_id':identity})
    if existing and await db['hotel_source_advances'].find_one({'_id':'group-'+identity,'events.0':{'$exists':True}}):
        raise HTTPException(409,'This group has recorded payments. Reconcile financial changes before editing its allocation charges; guest registration remains available per room.')
    if existing and await db['hotel_booking_advances'].find_one({'_id':{'$in':existing.get('bookingIds',[])},'events.0':{'$exists':True}}):
        raise HTTPException(409,'A room has recorded payments. Reconcile financial changes before editing group allocation charges; guest registration remains available per room.')
    if existing and existing.get('travelAllocationPlanId'):
        raise HTTPException(409,'Manage this linked group through its Travel allocation workflow.')
    if existing and existing['requestKey']!=payload.request_key: raise HTTPException(409,'Keep the original group request key when editing.')
    if payload.revision!=(existing or {}).get('revision',0): raise HTTPException(409,'This reservation group changed. Reload it before editing.')
    old_ids=set((existing or {}).get('bookingIds',[]))
    records=await bookings.list_all(db_name)
    if len(records)>=1000: raise HTTPException(409,'Complete reservation inventory is required for an atomic group decision.')
    inventory=await rooms.list_all(db_name);types={row.id:row for row in await room_types.list_all(db_name)}
    room_records=[row.model_dump() for row in inventory]
    type_records=[row.model_dump() | {'_id':row.id} for row in types.values()]
    limits=await db['hotel_inventory_limits'].find({
        'date':{'$gte':min(row.check_in for row in payload.allocations).isoformat(),
                '$lt':max(row.check_out for row in payload.allocations).isoformat()}
    }).limit(10001).to_list(length=10001)
    if len(limits)>10000:
        raise HTTPException(409,'Review the inventory calendar before reserving this group.')
    outsiders=[row.model_dump() for row in records if row.id not in old_ids]
    existing_children={row.id:row.model_dump() for row in records if row.id in old_ids}
    if old_ids-set(existing_children): raise HTTPException(409,'A group allocation is missing. Reconcile its booking history before editing.')
    children=[];quotes=[];currencies=set();guest_ids=set()
    for allocation in payload.allocations:
        booking_id=str(uuid5(NAMESPACE_URL,f'{identity}:{allocation.key}'))
        raw=allocation.model_dump(mode='json')
        if allocation.status=='cancelled':
            if booking_id not in existing_children: raise HTTPException(422,'Only an existing room allocation can be cancelled.')
            children.append(existing_children[booking_id]|{'status':'cancelled'});continue
        kind=types.get(allocation.room_type_id)
        if not kind or kind.is_test or kind.sample_data: raise HTTPException(422,'Select an operational room type in this hotel.')
        # Bulk reservations must use real registered rooms, never the calendar's
        # compatibility capacity for room types whose inventory is not set up.
        available_rooms=[row for row in inventory if row.room_type_id==kind.id
            and row.is_active and not row.is_test and not row.sample_data
            and str(row.status).lower().replace('_','-') not in {'maintenance','out-of-order','blocked','out-of-service'}]
        if not available_rooms:
            raise HTTPException(409,'No active rooms are available for this room type.')
        if allocation.room_number and not any(str(row.room_number).strip()==str(allocation.room_number).strip() for row in available_rooms):
            raise HTTPException(409,'Choose an active room belonging to the selected room type.')
        data=raw|{'id':booking_id,'group_id':identity,'allocation_key':allocation.key,'room_type_name':kind.name,
            'booking_ref':f'{payload.reference}/{allocation.key}','guest_email':payload.payer.email,'guest_phone':payload.payer.phone,
            'booking_source_id':payload.booking_source_id,'booking_source_detail':payload.booking_source_detail}
        registered=existing_children.get(booking_id)
        from app.services.kalp_hotel.room_type_options import validate_booking
        await validate_booking(db_name, data, registered)
        if registered and registered.get('registration_managed'):
            if (allocation.adults,allocation.children)!=(registered['adults'],registered['children']):
                raise HTTPException(409,'This room has saved guest registration. Keep its occupancy when editing the group.')
            for field in ('customer_id','co_guests','guest_name','guest_phone','guest_email','registration_pending','registration_managed'):
                data[field]=registered.get(field)
        await ensure_capacity(db_name,data)
        data=await validate_selection(db_name,data)
        if pricing_only:
            # Travel can estimate a rooming plan before Hotel guest onboarding.
            # A pricing-only hash is deliberately ineligible for group save.
            if data.get('customer_id') or data.get('co_guests'):
                raise HTTPException(422,'Price-only planning cannot submit guest profile links.')
        elif not data.get('registration_pending'):
            data=await validate_guests(db_name,data)
        elif not data.get('registration_managed'):
            # A group can reserve inventory before its rooming list is known.
            # Keep the unknown occupant empty; the payer is not an occupant.
            data|={'customer_id':None,'co_guests':None}
        for guest_id in [data.get('customer_id')]+[g.get('customer_id') or g.get('customerId') for g in data.get('co_guests') or []]:
            if guest_id and guest_id in guest_ids: raise HTTPException(422,'A linked guest cannot occupy multiple rooms in the same group allocation.')
            if guest_id: guest_ids.add(guest_id)
        if registered and str(registered.get('coupon_code') or '').upper() != str(data.get('coupon_code') or '').upper():
            raise HTTPException(409, 'An existing allocation keeps its coupon binding. Reconcile discounts separately.')
        quoted=await room_quote(db_name,data | {'_coupon_booking_id': booking_id if registered else None});currencies.add(quoted['currency'])
        data['coupon_code']=quoted.get('coupon',{}).get('code','')
        meal=Decimal(str(quoted['mealTotal']));meal_code=quoted.get('mealPlanCode','')
        data|={'base_quote':quoted,'nights':quoted['nights'],'total_room_cost':quoted['roomTotal'],'total_meal_cost':float(meal),'grand_total':quoted['total'],'meal_plan_code':meal_code,'currency':quoted['currency']}
        pending_inventory=outsiders+[row for row in children if row.get('status')!='cancelled']
        calendar=calendar_rows(type_records,room_records,pending_inventory,limits,allocation.check_in,quoted['nights'])
        capacity=next(row for row in calendar if row['roomTypeId']==kind.id)
        if any(day['remaining']<1 for day in capacity['dates'].values()):
            raise HTTPException(409,'This group includes dates that are closed or have insufficient room availability.')
        validate_room_assignment(data,room_records,pending_inventory)
        validate_capacity_availability(data,room_records,pending_inventory,kind.max_occupancy)
        from app.services.kalp_hotel.booking_edit import pending_without_room
        children.append(KalpHotelBooking(**pending_without_room(data)).model_dump())
        quotes.append({'key':allocation.key,'bookingId':booking_id,'roomNumber':allocation.room_number,'roomType':kind.name,'guests':allocation.adults+allocation.children,'nights':quoted['nights'],'room':quoted['roomTotal'],'meals':float(meal),'total':data['grand_total'],'currency':quoted['currency'],'mealQuantity':quoted['mealQuantity'],'mealRateUnit':quoted['mealRateUnit'],'coupon':quoted.get('coupon'),'baseQuoteHash':quoted['quoteHash'],'rateSource':quoted['source'],'nightlyRate':quoted['nightlyRate']})
    if len(currencies)>1: raise HTTPException(422,'A reservation group must use one currency. Do not combine different currencies.')
    new_ids={row['id'] for row in children}
    if old_ids-new_ids: raise HTTPException(422,'Keep existing allocations and cancel them explicitly; room history cannot be omitted.')
    if not existing and not quotes: raise HTTPException(422,'Create at least one active room allocation.')
    group_invoice=await db['hotel_invoices'].find_one({'sourceType':'group','groupId':identity,'status':'issued'})
    if group_invoice: raise HTTPException(409,'This group has an issued invoice. Financial edits/cancellation need a correction workflow; existing snapshots cannot be rewritten.')
    issued=await db['hotel_invoices'].find_one({'_id':{'$in':list(old_ids)},'status':'issued'}) if old_ids else None
    if issued: raise HTTPException(409,'An allocation already has an issued invoice. Do not reprice or consolidate it.')
    total=sum((Decimal(str(row['total'])) for row in quotes),Decimal('0'))
    quote={'allocations':quotes,'currency':next(iter(currencies),(existing or {}).get('currency','INR')),'total':float(total),'roomNights':sum(row['nights'] for row in quotes),'guests':payload.expected_guests}
    if pricing_only: quote['pricingOnly']=True
    quote['hash']=fingerprint({'input':payload.model_dump(mode='json',exclude={'quote_hash'}),'quote':quote})
    return identity,existing,children,quote


async def save(db_name,payload,actor,identity=None,*,on_saved=None):
    from app.services.kalp_hotel.business_compatibility import command_identity
    db=database(db_name);identity=identity or await command_identity(db,'hotel_reservation_groups',lambda scope:str(uuid5(NAMESPACE_URL,f'{scope}:group:{payload.request_key}')))
    existing=await db['hotel_reservation_groups'].find_one({'_id':identity})
    if existing and existing.get('lastRequestHash')==fingerprint(payload.model_dump(mode='json')):return public(existing)
    await require_transactions(db)
    async with inventory_lock(db_name):
        if payload.payer.profile_id and not await customers.get_by_id(db_name,payload.payer.profile_id):
            raise HTTPException(422,'Save the main contact profile in this business before reserving the group.')
        existing=await db['hotel_reservation_groups'].find_one({'_id':identity})
        signature=fingerprint(payload.model_dump(mode='json'))
        if existing and existing.get('lastRequestHash')==signature:return public(existing)
        identity,existing,children,quote=await plan(db_name,payload,identity)
        if payload.quote_hash!=quote['hash']:raise HTTPException(409,'Calculate and review the complete group quote again before saving.')
        now=datetime.now(UTC)
        doc={'_id':identity,'id':identity,'requestKey':payload.request_key,'reference':payload.reference,'payer':payload.payer.model_dump(),'revision':(existing or {}).get('revision',0)+1,'bookingIds':[row['id'] for row in children],'allocations':quote['allocations'],'currency':quote['currency'],'total':quote['total'],'roomNights':quote['roomNights'],'guests':payload.expected_guests,'input':payload.model_dump(mode='json',exclude={'quote_hash'}),'lastRequestHash':signature,'updatedAt':now,'updatedBy':actor,'createdAt':(existing or {}).get('createdAt',now),'status':'active' if quote['allocations'] else 'cancelled'}
        try:
            async with await db.client.start_session() as session:
                async with session.start_transaction():
                    fresh=await db['hotel_reservation_groups'].find_one({'_id':identity},session=session)
                    if (fresh or {}).get('revision',0)!=(existing or {}).get('revision',0):raise HTTPException(409,'Reservation group changed before save. Reload it.')
                    for child in children:
                        coupon=(child.get('base_quote') or {}).get('coupon')
                        if coupon and child.get('status') != 'cancelled':
                            from app.repositories.kalp_hotel.coupons import consume
                            await consume(db_name,coupon,child['id'],actor,session)
                        values=storage_fields(KalpHotelBooking,{k:v for k,v in child.items() if k not in {'id','created_at','updated_at'}})
                        await db['bookings'].update_one({'_id':child['id']},{'$set':values|{'updatedAt':now},'$setOnInsert':{'createdAt':now}},upsert=True,session=session)
                    await db['hotel_reservation_groups'].replace_one({'_id':identity},doc,upsert=True,session=session)
                    await db['audit_events'].insert_one({'action':'hotel.group.saved','groupId':identity,'revision':doc['revision'],'actorId':actor,'at':now},session=session)
                    if on_saved:
                        await on_saved(doc, session)
        except HTTPException:raise
        except Exception as error:raise HTTPException(503,'Atomic group save could not be confirmed, or Mongo transactions are unavailable. Reload the group before retrying.') from error
        return public(doc)
