"""Explicitly requested, reversible Hotel test batch. No integrations or real funds."""
from datetime import date, datetime, timedelta, UTC
from calendar import monthrange
from hashlib import sha256
from html import escape
import json
from bson import ObjectId
from fastapi import HTTPException
from app.services.kalp_hotel.finance_ledger import summarize
from app.services.kalp_hotel.inventory_lock import inventory_lock

COLLECTIONS = ('room_types', 'rooms', 'hotel_guests', 'bookings', 'hotel_invoices', 'hotel_finance_events')

def make_batch(tenant_id, property_id, slug, anchor, batch, existing_types=(), existing_rooms=(), existing_bookings=()):
    """Deterministic identities and integer financial amounts; dates use the supplied local day."""
    if anchor.day < 7: raise HTTPException(422, 'Choose a date on or after day seven for this six-month review batch.')
    key = f'{tenant_id}:{property_id}:{batch}'
    oid = lambda kind, i: ObjectId(sha256(f'{key}:{kind}:{i}'.encode()).hexdigest()[:24])
    common = {'generatedForReview': True, 'seedBatchId': batch, 'source': 'authorized-hotel-review', 'notificationsSuppressed': True}
    rows = {name: [] for name in COLLECTIONS}
    types={key:r for r in existing_types for key in [str(r['_id']),str(r.get('id') or r['_id'])]}
    by_name={str(r.get('roomName') or r.get('room_name') or r.get('name') or '').strip().casefold():r for r in existing_types}
    for i, name in enumerate(('Standard', 'Deluxe', 'Executive', 'Suite')):
        if name.casefold() in by_name:continue
        row=common | {'_id':oid('type',i),'roomName':name,'roomCategory':name,'maxOccupancy':2,'basePrice':2000+i*500,'currency':'INR'}
        rows['room_types'].append(row);types[str(row['_id'])]=row;by_name[name.casefold()]=row
    inventory=[]
    for r in existing_rooms:
        type_id=str(r.get('roomTypeId') or r.get('room_type_id') or '')
        if r.get('isTest') or r.get('sampleData') or r.get('isActive') is False or type_id not in types:continue
        t=types[type_id]
        inventory.append({'roomNumber':str(r.get('roomNumber') or r.get('room_number')),'roomTypeId':type_id,'roomTypeName':t.get('roomName') or t.get('room_name') or '', 'basePrice':t.get('basePrice') or t.get('base_price') or 2000})
    # A property with no physical-room records receives ordinary review inventory.
    # The manifest records its origin and exact IDs, with no changes to existing rooms.
    if not inventory:
        if existing_rooms:raise HTTPException(409,'No eligible existing rooms are available for this review cohort.')
        for i,name in enumerate(('Standard','Deluxe','Executive','Suite')):
            t=by_name[name.casefold()]
            r=common | {'_id':oid('room',i),'roomNumber':str(101+i),'roomTypeId':str(t.get('id') or t['_id']),'roomTypeName':name,'isActive':True,'status':'available','basePrice':t.get('basePrice') or t.get('base_price') or 2000}
            rows['rooms'].append(r);inventory.append(r)
    inventory.sort(key=lambda r:r['roomNumber'])
    reserved=list(existing_bookings)
    def vacant(room,arrival,departure):
        for old in reserved:
            if str(old.get('status','')).lower() in ('cancelled','canceled','rejected','no-show'):continue
            if str(old.get('roomNumber') or old.get('room_number') or '')!=room['roomNumber']:continue
            start=str(old.get('checkIn') or old.get('check_in') or '')[:10];end=str(old.get('checkOut') or old.get('check_out') or '')[:10]
            if start and end and start<departure.isoformat() and end>arrival.isoformat():return False
        return True
    names = ('Aster', 'Birch', 'Cedar', 'Dahlia', 'Elm', 'Fern', 'Grove', 'Hazel', 'Iris', 'Juniper')
    for i, name in enumerate(names):
        rows['hotel_guests'].append(common | {'_id': oid('guest', i), 'firstName': name, 'lastName': 'Guest', 'email': f'hotel-review-{i+1}@example.invalid', 'phone': '', 'nationality': '', 'dob': f'199{ i%10 }-02-15', 'address': f'{i+1} Fictional Lane, Example City', 'company': 'Synthetic review dataset', 'notes': 'No contact delivery. Phone intentionally absent. NOT a real person or verified identity.', 'vip': False})
    month_zero=anchor.year*12+anchor.month-1-5
    per_month=[4,3,3,3,4,3]
    index=0
    for month_index, count in enumerate(per_month):
        absolute=month_zero+month_index;year,month=absolute//12,absolute%12+1
        for j in range(count):
            i=index;index+=1;day=(2+j*6) if month_index<5 else (1,4,max(6,anchor.day-2))[j]
            nights=2+(i%2);choice=None
            last=min(monthrange(year,month)[1],anchor.day if month_index==5 else 31)
            for candidate in [day]+[d for d in range(1,last+1) if d!=day]:
                arrival=date(year,month,candidate);departure=arrival+timedelta(days=nights)
                for room in inventory[i%len(inventory):]+inventory[:i%len(inventory)]:
                    if vacant(room,arrival,departure):choice=(arrival,departure,room);break
                if choice:break
            if choice is None:raise HTTPException(409,'No conflict-free room dates are available in the requested review month.')
            arrival,departure,room=choice
            status='cancelled' if i in (2,8,14) else 'no-show' if i==11 else 'checked-in' if departure>anchor else 'checked-out'
            guest=rows['hotel_guests'][i%10];rate=float(room['basePrice']);total=(departure-arrival).days*rate
            timestamp=datetime.combine(arrival,datetime.min.time(),UTC).isoformat()
            booking=common | {'_id':oid('booking',i),'bookingRef':f'REV-{str(oid("series",0))[-6:]}-{i+1:02}','customerId':str(guest['_id']),'coGuests':[], 'guestName':guest['firstName']+' '+guest['lastName'],'guestEmail':guest['email'],'guestPhone':'', 'roomTypeId':room['roomTypeId'],'roomTypeName':room['roomTypeName'],'roomNumber':room['roomNumber'], 'checkIn':arrival.isoformat(),'checkOut':departure.isoformat(),'nights':(departure-arrival).days,'status':status,'adults':1,'children':0, 'bookingTimezone':'Asia/Kolkata','currency':'INR','totalRoomCost':total,'totalMealCost':0,'grandTotal':total, 'bookingSource':['Website','Phone','Walk-in'][i%3],'createdAt':timestamp,'updatedAt':timestamp}
            rows['bookings'].append(booking);reserved.append(booking)
            if status in ('cancelled','no-show'): continue
            identity=str(booking['_id']);number=f'TEST-{str(oid("series",0))[-6:]}-{i+1:03}'
            client={'name':booking['guestName'],'email':guest['email'],'address':guest['address']}
            data={'business':{'name':'TEST simulation · '+slug,'address_line1':'Fictional billing identity; not a fiscal document'},'currency':{'code':'INR','symbol':'INR '},'invoice':{'number':number,'date':min(departure,anchor).isoformat(),'client':client,'tax':{'enabled':False},'items':[{'description':'Simulated room stay','quantity':booking['nights'],'rate':rate,'amount':total}], 'totals':{'subtotal':total,'tax_total':0,'total_payable':total},'badge_text':'TEST SIMULATION — NOT A TAX INVOICE'}}
            source_hash=sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
            html=f'<html><body><h1>TEST SIMULATION — NOT A TAX INVOICE</h1><h2>{escape(number)}</h2><p>{escape(slug)} / {escape(booking["guestName"])}</p><p>{arrival} to {departure} · {booking["nights"]} nights × INR {rate}</p><p>Total INR {total}; simulated tax INR 0. No real payment or tax evidence.</p></body></html>'
            invoice=common | {'_id':identity,'bookingId':identity,'sourceType':'booking','status':'issued','number':number,'data':data,'sourceHash':source_hash,'html':html,'issuedAt':min(departure,anchor).isoformat(),'updatedAt':timestamp,'paymentStatus':'simulation'}
            rows['hotel_invoices'].append(invoice)
            amount=round(total*100) if i%3==0 else round(total*50) if i%3==1 else 0
            if amount:
                rows['hotel_finance_events'].append(common | {'_id':str(oid('receipt',i)),'invoiceId':identity,'invoiceNumber':number,'kind':'receipt','amountMinor':amount,'currency':'INR','mode':'simulation','method':'simulation','reference':f'TEST-RECEIPT-{i+1}','reason':'Authorized temporary review data; no funds moved.','createdAt':min(departure,anchor).isoformat(),'sourceHash':source_hash,'actorId':'test-batch'})
    return rows

async def create_batch(db, session, property_id, anchor, batch):
    async with inventory_lock(db.name):
        batch_key=f'{property_id or "legacy"}:{batch}'
        existing=await db['hotel_review_batches'].find_one({'_id':batch_key})
        if existing:
            if existing['anchor']!=anchor.isoformat():raise HTTPException(409,'This batch key was already used for a different date.')
            return {k:v for k,v in existing.items() if k not in {'_id','_property_id'}}
        inventory={}
        for name in ('room_types','rooms','bookings'):
            records=await db[name].find({}, {'images':0}).limit(10001).to_list(length=10001)
            if len(records)>10000:raise HTTPException(409,'Review planning limit reached; no records were written.')
            inventory[name]=records
        rows=make_batch(session.tenant_id,property_id,session.tenant_slug,anchor,batch,inventory['room_types'],inventory['rooms'],inventory['bookings'])
        manifest={'batchId':batch,'tenantId':session.tenant_id,'tenantSlug':session.tenant_slug,'propertyId':property_id,'anchor':anchor.isoformat(),'isTest':True,'source':'authorized-hotel-review','createdBy':session.user_id,'createdAt':datetime.now(UTC).isoformat(),'entities':{name:[str(r['_id']) for r in records] for name,records in rows.items()},'documents':[], 'cleanupOrder':['media_private_payloads','media','hotel_finance_events','hotel_invoices','bookings','hotel_guests','rooms','room_types','hotel_review_batches']}
        try:
            async with await db.client.start_session() as transaction:
                async with transaction.start_transaction():
                    for name,records in rows.items():
                        for row in records:await db[name].insert_one(row,session=transaction)
                    await db['hotel_review_batches'].insert_one({'_id':batch_key,**manifest},session=transaction)
                    await db['audit_events'].insert_one({'action':'hotel.test_batch.created','batchId':batch,'actorId':session.user_id,'at':datetime.now(UTC)},session=transaction)
        except Exception as error:
            raise HTTPException(503,'Test batch could not be committed atomically. Read the manifest before retrying.') from error
        return manifest

async def finance_projection(db):
    invoices=await db['hotel_invoices'].find({'status':'issued'}).limit(1001).to_list(length=1001)
    events=await db['hotel_finance_events'].find({}).limit(5001).to_list(length=5001)
    if len(invoices)>1000 or len(events)>5000:raise HTTPException(409,'Invoice settlement projection exceeds its supported limit.')
    return [summarize(invoice,[e for e in events if str(e['invoiceId'])==str(invoice['_id'])]) | {'bookingId':invoice['bookingId']} for invoice in invoices]
