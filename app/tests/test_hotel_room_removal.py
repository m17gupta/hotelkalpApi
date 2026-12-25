from copy import deepcopy
from bson import ObjectId
import pytest
from app.tests.test_hotel_floor_settings import setup

@pytest.fixture(autouse=True)
def isolated_removal_database(client,monkeypatch):
    from datetime import datetime,UTC
    from app.db import mongo
    from app.repositories.kalp_hotel import catalog_state
    from app.services.kalp_hotel import room_removal
    class FixtureClock(datetime):
        @classmethod
        def now(cls,tz=None):return datetime(2026,12,4,12,tzinfo=UTC).astimezone(tz)
    monkeypatch.setattr(catalog_state,'get_hotel_database',mongo.get_runtime_motor_database)
    monkeypatch.setattr(room_removal,'datetime',FixtureClock)

def fixture(client,slug):
    headers,db,name=setup(client,slug)
    kind,source,target=ObjectId(),ObjectId(),ObjectId()
    db['room_types'].insert_one({'_id':kind,'roomName':'Suite','basePrice':2000,'maxOccupancy':3,'currency':'INR'})
    db['rooms'].insert_many([{'_id':r,'roomNumber':n,'roomTypeId':str(kind),'isActive':True} for r,n in [(source,'301'),(target,'302')]])
    booking={'_id':ObjectId(),'bookingRef':'STAY-1','roomNumber':'301','roomTypeId':str(kind),'status':'confirmed','checkIn':'2027-01-03','checkOut':'2027-01-05','adults':2,'grandTotal':3456,'baseQuote':{'roomTotal':3456}}
    db['bookings'].insert_one(deepcopy(booking))
    return headers,db,source,target,booking

def command(preview,action,target=None,key='room-action-test'):
    return {'action':action,'target_room_id':str(target) if target else None,'preview_hash':preview['previewHash'],'request_key':key}

def test_preview_transfer_receipt_conflict_and_history(client,transactional_mongo):
    h,db,source,target,booking=fixture(client,'removal-transfer')
    invoice={'_id':'transfer-invoice','bookingId':str(booking['_id']),'status':'issued','snapshot':{'total':3456}}
    db['hotel_invoices'].insert_one(deepcopy(invoice))
    past=booking|{'_id':ObjectId(),'checkIn':'2020-01-01','checkOut':'2020-01-02'}
    db['bookings'].insert_one(deepcopy(past))
    path=f'/hotel/rooms/{source}'
    params={'action':'transfer','targetRoomId':str(target)}
    response=client.get(path+'/removal-preview',headers=h,params=params)
    assert response.status_code==200,response.text
    preview=response.json();assert preview['transferAllowed'] and preview['transferCount']==1
    blocker=booking|{'_id':ObjectId(),'roomNumber':'302'}
    db['bookings'].insert_one(blocker)
    rejected=client.get(path+'/removal-preview',headers=h,params=params).json()
    assert not rejected['transferAllowed'] and 'overlapping' in rejected['transferReason']
    assert client.post(path+'/removal',headers=h,json=command(preview,'transfer',target)).status_code==409
    assert db['bookings'].find_one({'_id':booking['_id']})==booking
    db['bookings'].delete_one({'_id':blocker['_id']})
    preview=client.get(path+'/removal-preview',headers=h,params=params).json()
    body=command(preview,'transfer',target)
    result=client.post(path+'/removal',headers=h,json=body)
    assert result.status_code==200,result.text
    assert result.json()['transferredBookings']==1
    assert client.post(path+'/removal',headers=h,json=body).json()==result.json()
    moved=db['bookings'].find_one({'_id':booking['_id']})
    assert moved['roomNumber']=='302' and moved['grandTotal']==3456 and moved['baseQuote']==booking['baseQuote']
    assert not db['rooms'].find_one({'_id':source})['isActive']
    assert db['audit_events'].count_documents({'action':'hotel.room.transfer'})==1
    assert db['hotel_invoices'].find_one({'_id':invoice['_id']})==invoice
    assert db['bookings'].find_one({'_id':past['_id']})==past

def test_removal_rolls_back_if_audit_cannot_be_saved(client,transactional_mongo,monkeypatch):
    import pytest
    from app.repositories.kalp_hotel import catalog_state
    h,db,source,_,booking=fixture(client,'removal-rollback')
    path=f'/hotel/rooms/{source}'
    preview=client.get(path+'/removal-preview',headers=h,params={'action':'delete'}).json()
    collection_type=type(catalog_state.database(db.name)['audit_events'])
    original=collection_type.insert_one
    async def failing(self,document,*args,**kwargs):
        if document.get('action')=='hotel.room.delete':raise RuntimeError('Fixture audit failure')
        return await original(self,document,*args,**kwargs)
    monkeypatch.setattr(collection_type,'insert_one',failing)
    with pytest.raises(RuntimeError,match='Fixture audit failure'):
        client.post(path+'/removal',headers=h,json=command(preview,'delete'))
    assert db['rooms'].find_one({'_id':source}) is not None
    assert db['bookings'].find_one({'_id':booking['_id']})==booking
    assert db['hotel_command_receipts'].count_documents({})==0

def test_reviewed_delete_lists_bookings_blocks_invoices_and_isolates_business(client,transactional_mongo):
    h,db,source,target,booking=fixture(client,'removal-delete')
    path=f'/hotel/rooms/{source}'
    invoice={'_id':'saved-invoice','bookingIds':[str(booking['_id'])],'status':'issued','number':'INV-TEST'}
    db['hotel_invoices'].insert_one(invoice)
    preview=client.get(path+'/removal-preview',headers=h,params={'action':'delete'}).json()
    assert not preview['deleteAllowed'] and len(preview['invoices'])==1 and len(preview['bookings'])==1
    assert client.post(path+'/removal',headers=h,json=command(preview,'delete')).status_code==409
    assert db['hotel_invoices'].find_one({'_id':invoice['_id']})==invoice
    other,_,_=setup(client,'removal-other')
    assert client.get(path+'/removal-preview',headers=other).status_code==404
    # Fixture-only removal of the blocking invoice exercises an ordinary unbilled booking.
    db['hotel_invoices'].delete_one({'_id':invoice['_id']})
    preview=client.get(path+'/removal-preview',headers=h,params={'action':'delete'}).json()
    body=command(preview,'delete')
    saved=client.post(path+'/removal',headers=h,json=body)
    assert saved.status_code==200,saved.text
    assert saved.json()['deletedBookings']==1 and saved.json()['outcome']=='deleted'
    assert db['bookings'].find_one({'_id':booking['_id']}) is None
    assert client.post(path+'/removal',headers=h,json=body).json()==saved.json()

def test_stale_review_and_staff_are_rejected(client,transactional_mongo):
    from app.core.security import SessionContext,get_current_session
    h,db,source,_,booking=fixture(client,'removal-stale')
    path=f'/hotel/rooms/{source}'
    preview=client.get(path+'/removal-preview',headers=h,params={'action':'delete'}).json()
    db['bookings'].update_one({'_id':booking['_id']},{'$set':{'guestName':'Changed'}})
    assert client.post(path+'/removal',headers=h,json=command(preview,'delete')).status_code==409
    tenant=client.get('/platform/tenant',headers=h).json()['tenants'][0]
    session=SessionContext(user_id='staff',email='staff@example.invalid',tenant_id=tenant['id'],tenant_slug='removal-stale',agency_id=None,role='hotel_housekeeping',tenant_db_name=db.name,permissions=['hotel.rooms.manage','hotel.rooms.read','hotel.reservations.read','hotel.reservations.manage','hotel.finance.read'])
    client.app.dependency_overrides[get_current_session]=lambda:session
    try:assert client.get(path+'/removal-preview').status_code==403
    finally:client.app.dependency_overrides.pop(get_current_session,None)
