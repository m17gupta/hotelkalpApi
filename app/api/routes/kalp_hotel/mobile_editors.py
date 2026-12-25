"""Commands for existing Hotel records used by the mobile editors.

This module adds no shadow copy of rooms, guests or bookings. All writes use the
canonical business-scoped collections and preserve unrelated fields.
"""
from datetime import UTC, datetime
from hashlib import sha256
import json
import re
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Request, File, UploadFile, Form
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from app.core.security import get_current_session
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database, property_identity, PropertyCollection
from app.db.mongo import get_runtime_motor_database
from app.repositories.kalp_hotel import customers, bookings, rooms, room_types
from app.repositories.kalp_hotel.compatibility import storage_fields, identity_filter, map_identity
from app.models.kalp_hotel.rooms import KalpHotelRoom
from app.models.kalp_hotel.customers import KalpHotelCustomer
from app.models.kalp_hotel.bookings import KalpHotelBooking
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.room_attributes import validate_room
from app.schemas.kalp_hotel.rooms import CreateRoomRequest

router = APIRouter(tags=['Hotel mobile editors'])


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def database(session):
    return get_hotel_database(get_settings(), database_name=session.tenant_db_name)


def grant(session, value):
    if value not in (session.permissions or []): raise HTTPException(403, 'Your role does not permit this action.')


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class GuestIdentity(StrictModel):
    type: StrictStr = Field(min_length=1, max_length=80)
    number: StrictStr = Field(default='', max_length=100)
    proof: dict | None = None


class GuestProfile(StrictModel):
    sourceHash: str | None = None
    name: str = Field(min_length=2, max_length=160)
    phone: str = Field(default='', max_length=40)
    email: str = Field(default='', max_length=160)
    notes: str = Field(default='', max_length=4000)
    photo: dict | None = None
    proof: dict | None = None
    proofType: str = Field(default='', max_length=80)
    proofNumber: StrictStr = Field(default='', max_length=100)
    identities: list[GuestIdentity] = Field(default_factory=list, max_length=20)


def serialize_profile(record, doc):
    details = doc.get('profileDetails') or {}
    result = {'id': str(record.id), 'profileId':str(record.id),
              'name':f'{record.first_name} {record.last_name}'.strip(), 'phone':record.phone or '',
              'email':record.email or '', 'notes':record.notes or '', 'updatedAt':str(record.updated_at or ''), **details}
    # Preserve the original legacy ID as text until the user explicitly edits it.
    if not details and record.aadhar_no: result |= {'proofType':'Aadhaar','proofNumber':str(record.aadhar_no)}
    result['sourceHash'] = digest(result)
    return result


async def profile(session, identity):
    record = await customers.get_by_id(session.tenant_db_name, identity)
    if not record: raise HTTPException(404, 'Guest profile not found in this business.')
    doc = await database(session)['hotel_guests'].find_one({'_id':customers._to_object_id(identity)}) or {}
    return serialize_profile(record,doc)


@router.get('/customers/profiles')
async def profiles(search:str=Query(default='',max_length=120),unassigned:bool=False,offset:int=Query(default=0,ge=0,le=1000000),
                   limit:int=Query(default=50,ge=1,le=100),session=Depends(get_current_session)):
    db=database(session)
    own,legacy=db['hotel_guests'],db['customers']
    search_query={'$or':[{key:{'$regex':re.escape(search.strip()),'$options':'i'}} for key in ('firstName','lastName','email','phone')]+[
        {'$expr':{'$regexMatch':{'input':{'$concat':[{'$ifNull':['$firstName','']},' ',{'$ifNull':['$lastName','']}]},'regex':re.escape(search.strip()),'options':'i'}}}]} if search.strip() else {}
    # Two bounded collection reads, with a property-scoped anti-join for legacy
    # profiles already imported under their original identity. No per-row reads.
    def scoped(collection,query): return collection.query(query) if isinstance(collection,PropertyCollection) else query
    unmatched=[{'$lookup':{'from':'bookings','let':{'identity':{'$toString':'$_id'}},'pipeline':[
        {'$match':scoped(db['bookings'],{'$expr':{'$or':[{'$eq':['$customerId','$$identity']},
            {'$in':['$$identity',{'$ifNull':['$coGuests.customerId',[]]}]}]}})},
        {'$limit':1},{'$project':{'_id':1}}],'as':'stays'}},{'$match':{'stays':{'$eq':[]}}}] if unassigned else []
    own_base=[{'$match':scoped(own,search_query)}]+unmatched
    legacy_base=[{'$match':scoped(legacy,customers.LEGACY_GUEST | search_query)},
                 {'$lookup':{'from':'hotel_guests','let':{'identity':'$_id'},'pipeline':[
                     {'$match':scoped(own,{'$expr':{'$eq':['$_id','$$identity']}})},
                     {'$project':{'_id':1}}],'as':'imported'}},
                 {'$match':{'imported':{'$eq':[]}}}]+unmatched
    raw_legacy=legacy.collection if isinstance(legacy,PropertyCollection) else legacy
    raw_own=own.collection if isinstance(own,PropertyCollection) else own
    own_total=await raw_own.aggregate(own_base+[{'$count':'total'}]).to_list(length=1)
    own_count=own_total[0]['total'] if own_total else 0
    counted=await raw_legacy.aggregate(legacy_base+[{'$count':'total'}]).to_list(length=1)
    total=own_count+(counted[0]['total'] if counted else 0)
    rows=await raw_own.aggregate(own_base+[{'$sort':{'_id':1}},{'$skip':offset},{'$limit':limit}]).to_list(length=limit) if offset<own_count else []
    if len(rows)<limit:
        rows+=await raw_legacy.aggregate(legacy_base+[{'$sort':{'_id':1}},{'$skip':max(0,offset-own_count)},
            {'$limit':limit-len(rows)},{'$project':{'imported':0}}]).to_list(length=limit-len(rows))
    items=[]
    for row in rows:
        record=KalpHotelCustomer(**{**row,'id':str(row['_id'])})
        items.append(serialize_profile(record,row))
    return {'items':items,'total':total,'offset':offset,'limit':limit,'nextOffset':offset+len(items) if offset+len(items)<total else None}


@router.get('/customers/profiles/{identity}')
async def get_profile(identity:str,session=Depends(get_current_session)):
    return await profile(session,identity)


async def attachment(session, guest_id, value, purpose):
    if value is None: return None
    identity = value.get('mediaId')
    try: mid = ObjectId(identity)
    except Exception: raise HTTPException(422,'Select an uploaded private guest file.') from None
    raw=get_runtime_motor_database(get_settings(),database_name=session.tenant_db_name)
    asset=await raw['media'].find_one({'_id':mid,'category':'customer','relatedId':guest_id,'visibility':'private'})
    if not asset: raise HTTPException(422,'Guest document belongs to another profile or is unavailable.')
    if purpose=='Photo' and asset.get('type') not in {'image/jpeg','image/png'}: raise HTTPException(422,'Guest portraits require JPEG or PNG.')
    return {'id':str(mid),'mediaId':str(mid),'name':asset['filename'],'mime':asset['type'],
            'purpose':purpose,'source':'File selected','createdAt':str(asset['createdAt'])}


@router.put('/customers/profiles/{identity}')
async def save_profile(identity:str,payload:GuestProfile,session=Depends(get_current_session)):
    db=database(session)
    async with inventory_lock(session.tenant_db_name):
        old=await customers.get_by_id(session.tenant_db_name,identity)
        if old:
            current=await profile(session,identity)
            receipt=await db['hotel_guests'].find_one({'_id':customers._to_object_id(identity)},{'_profileRequestHash':1})
            if receipt and receipt.get('_profileRequestHash')==digest(payload.model_dump()): return current
            if current['sourceHash']!=payload.sourceHash: raise HTTPException(409,'Guest profile changed. Reload before saving.')
        elif payload.sourceHash or not re.fullmatch(r'guest[-_][A-Za-z0-9_-]{8,100}',identity):
            raise HTTPException(422,'Use a new guest identifier or reload the existing profile.')
        old_doc=await db['hotel_guests'].find_one({'_id':customers._to_object_id(identity)}) or {}
        details={**(old_doc.get('profileDetails') or {}), **{key:getattr(payload,key) for key in ('proofType','proofNumber')}}
        details['photo']=await attachment(session,identity,payload.photo,'Photo')
        details['proof']=await attachment(session,identity,payload.proof,'ID proof')
        details['identities']=[{'type':item.type,'number':item.number,'proof':await attachment(session,identity,item.proof,'ID proof')} for item in payload.identities]
        first,*last=payload.name.strip().split(' ')
        fields={'firstName':first,'lastName':' '.join(last),'phone':payload.phone.strip(),'email':payload.email.strip(),
                'notes':payload.notes,'profileDetails':details,'updatedAt':datetime.now(UTC),'_profileRequestHash':digest(payload.model_dump())}
        if old:
            # Import a legacy Hotel profile in place under the same stable ID;
            # authenticated commerce customers are excluded by the repository.
            preserved=storage_fields(KalpHotelCustomer,old.model_dump(exclude={'id'}))
            preserved={key:value for key,value in preserved.items() if key not in fields}
            await db['hotel_guests'].update_one({'_id':customers._to_object_id(identity)},
                {'$set':fields,'$setOnInsert':preserved},upsert=True)
        else:
            await db['hotel_guests'].insert_one({'_id':identity,**fields,'createdAt':datetime.now(UTC)})
        return await profile(session,identity)


@router.post('/customers/profiles/{identity}/files',status_code=201)
async def upload_guest_file(identity:str,request:Request,file:UploadFile=File(...),purpose:str=Form('ID proof'),session=Depends(get_current_session)):
    from app.api.routes.media.hotel import upload
    if purpose not in {'ID proof','Photo','Registration','Other document'}: raise HTTPException(422,'Choose a supported guest file purpose.')
    await profile(session,identity)
    return await upload(request=request,file=file,category='customer',related_id=identity,label=file.filename or 'Guest file',document_type=purpose,session=session)


@router.get('/customers/profiles/{identity}/files/{media_id}')
async def read_guest_file(identity:str,media_id:str,session=Depends(get_current_session)):
    from app.api.routes.media.hotel import private_content
    await profile(session,identity)
    try: mid=ObjectId(media_id)
    except Exception: raise HTTPException(404,'Private file not found.') from None
    raw=get_runtime_motor_database(get_settings(),database_name=session.tenant_db_name)
    if not await raw['media'].find_one({'_id':mid,'relatedId':identity,'category':'customer','visibility':'private'}): raise HTTPException(404,'Private file not found for this guest.')
    return await private_content(media_id,session)


class RoomsBatch(StrictModel):
    requestKey: str = Field(min_length=8,max_length=100,pattern=r'^[A-Za-z0-9_-]+$')
    rooms: list[CreateRoomRequest] = Field(min_length=1,max_length=50)


@router.post('/rooms/batch',status_code=201)
async def create_rooms(payload:RoomsBatch,session=Depends(get_current_session)):
    from app.services.kalp_hotel.room_batches import persist_batch, resume_batch
    from app.schemas.kalp_hotel.room_attributes import validate_attributes
    db=database(session)
    signature=digest(payload.model_dump(mode='json'))
    key=digest([property_identity(session.tenant_db_name),session.user_id,payload.requestKey])
    async with inventory_lock(session.tenant_db_name):
        previous=await db['hotel_command_receipts'].find_one({'_id':key})
        if previous:
            if previous['signature']!=signature: raise HTTPException(409,'Request key was already used for different rooms.')
            rows = await resume_batch(db, previous)
            return {'items':[KalpHotelRoom(**map_identity(row)) for row in rows], 'confirmed': True}
        existing=await rooms.list_all(session.tenant_db_name)
        types={item.id:item for item in await room_types.list_all(session.tenant_db_name)}
        numbers={str(row.room_number).strip() for row in existing}
        documents=[]
        for item in payload.rooms:
            data=item.model_dump()
            number=item.room_number.strip()
            if not number or number in numbers: raise HTTPException(409,'Every room needs a unique number in this business.')
            numbers.add(number)
            room_type = types.get(item.room_type_id)
            if not room_type: raise HTTPException(422, 'Select a room type belonging to this hotel.')
            try: validate_attributes(room_type.attributes, data.get('attribute_overrides', {}))
            except ValueError as error: raise HTTPException(422, str(error)) from None
            data['room_number']=number
            data['room_type_name']=room_type.name
            await validate_room(session.tenant_db_name, data)
            from app.services.kalp_hotel.floors import resolve
            await resolve(session.tenant_db_name, data, enroll=True, actor=session.user_id)
            now=datetime.now(UTC)
            documents.append({'_id':ObjectId(),**storage_fields(KalpHotelRoom,data),'createdBy':session.user_id,'createdAt':now,'updatedAt':now})
        rows=await persist_batch(db,key,signature,documents)
        return {'items':[KalpHotelRoom(**map_identity(row)) for row in rows], 'confirmed': True}


@router.get('/rooms/batch/{request_key}')
async def room_batch_status(request_key:str,session=Depends(get_current_session)):
    from app.services.kalp_hotel.room_batches import batch_state
    grant(session, 'hotel.rooms.read')
    if not re.fullmatch(r'[A-Za-z0-9_-]{8,100}',request_key): raise HTTPException(422,'Invalid room batch reference.')
    db=database(session)
    key=digest([property_identity(session.tenant_db_name),session.user_id,request_key])
    receipt=await db['hotel_command_receipts'].find_one({'_id':key})
    if not receipt: return {'status':'not_received','confirmedCount':0}
    state=await batch_state(db,receipt)
    return {key:value for key,value in state.items() if key!='rows'} | {'items':[KalpHotelRoom(**map_identity(row)) for row in state['rows']]}


class GuestAssignment(StrictModel):
    sourceHash: str
    leadId: str | None = None
    companions: list[dict] = Field(default_factory=list,max_length=100)


@router.get('/bookings/{identity}/registration')
async def registration(identity:str,session=Depends(get_current_session)):
    booking=await bookings.get_by_id(session.tenant_db_name,identity)
    if not booking: raise HTTPException(404,'Booking not found.')
    ids=[booking.customer_id]+[g.get('customerId') for g in booking.co_guests or []]
    return {'bookingId':identity,'sourceHash':digest(booking.model_dump()),'pending':booking.registration_pending,
            'leadId':booking.customer_id,'companions':booking.co_guests or [],
            'profiles':[await profile(session,i) for i in ids if i]}


@router.put('/bookings/{identity}/registration')
async def assign_registration(identity:str,payload:GuestAssignment,session=Depends(get_current_session)):
    from app.services.kalp_hotel.transaction_support import require_transactions
    initial=await bookings.get_by_id(session.tenant_db_name,identity)
    if not initial: raise HTTPException(404,'Booking not found.')
    if initial.group_id: await require_transactions(database(session))
    async with inventory_lock(session.tenant_db_name):
        booking=await bookings.get_by_id(session.tenant_db_name,identity)
        if not booking: raise HTTPException(404,'Booking not found.')
        if booking.group_id: await require_transactions(database(session))
        if digest(booking.model_dump())!=payload.sourceHash: raise HTTPException(409,'Stay changed. Reload its guest registration.')
        if booking.status in {'cancelled','checked_out'}: raise HTTPException(409,'Closed stay registration cannot be changed.')
        guests=[]
        lead=await customers.get_by_id(session.tenant_db_name,payload.leadId) if payload.leadId else None
        if payload.leadId and not lead: raise HTTPException(422,'Select a primary profile in this business.')
        ids={str(lead.id)} if lead else set()
        counts={'adult':1 if lead else 0,'child':0}
        for item in payload.companions:
            kind=item.get('kind'); row=await customers.get_by_id(session.tenant_db_name,str(item.get('customerId') or ''))
            if kind not in counts or not row or str(row.id) in ids: raise HTTPException(422,'Use distinct saved guest profiles with adult/child types.')
            ids.add(str(row.id)); counts[kind]+=1; guests.append({'customerId':str(row.id),'kind':kind})
        if counts['adult']>booking.adults or counts['child']>booking.children: raise HTTPException(422,'Guest assignments exceed the stay occupancy.')
        pending=not lead or counts['adult']!=booking.adults or counts['child']!=booking.children
        if booking.status=='checked_in' and pending: raise HTTPException(422,'A checked-in stay requires every guest profile.')
        changes={'customer_id':str(lead.id) if lead else None,'co_guests':guests,'registration_pending':pending,'registration_managed':True,
                 'guest_name':f'{lead.first_name} {lead.last_name}'.strip() if lead else '',
                 'guest_phone':lead.phone or '' if lead else '', 'guest_email':lead.email or '' if lead else ''}
        db=database(session)
        if booking.group_id and ids:
            duplicate=await db['bookings'].find_one({'groupId':booking.group_id,'status':{'$ne':'cancelled'},
                '_id':{'$ne':bookings._to_object_id(identity)},'$or':[{'customerId':{'$in':list(ids)}},{'coGuests.customerId':{'$in':list(ids)}}]})
            if duplicate: raise HTTPException(422,'A guest cannot be registered in two rooms in the same group.')
        if booking.group_id:
            # Keep registration and the group's edit revision in one transaction.
            # Future room/price edits preserve the independently saved rooming list.
            async with await db.client.start_session() as transaction:
                async with transaction.start_transaction():
                    result=await db['hotel_reservation_groups'].update_one({'_id':booking.group_id},
                        {'$inc':{'revision':1},'$set':{'updatedAt':datetime.now(UTC)},'$unset':{'lastRequestHash':''}},session=transaction)
                    if result.matched_count!=1: raise HTTPException(409,'The reservation group is unavailable. Reload before assigning guests.')
                    await db['bookings'].update_one(await identity_filter(db['bookings'],identity),
                        {'$set':storage_fields(KalpHotelBooking,changes)|{'updatedAt':datetime.now(UTC)}},session=transaction)
        else:
            await bookings.update(session.tenant_db_name,identity,changes)
        return await registration(identity,session)


# Kept inside the existing protected Hotel router; the shared global router is unchanged.
from app.api.routes.kalp_hotel.mobile_operations import router as mobile_workspace_router
router.include_router(mobile_workspace_router)
