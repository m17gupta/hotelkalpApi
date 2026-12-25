"""Hotel business-only runtime, preserving historical rows and replay identities."""
import asyncio
from bson import ObjectId
import pytest
from fastapi import HTTPException
from app.tests.test_hotel_media_scope import setup
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database


def seeded(client):
    h,db=setup(client,'business-only-hotel')
    kind=ObjectId()
    db['hotel_properties'].insert_many([{'_id':'old-a','name':'Old A'},{'_id':'old-b','name':'Old B','enabled':False}])
    db['room_types'].insert_one({'_id':kind,'name':'Business Room','maxOccupancy':2,'basePrice':100,'currency':'INR'})
    for index,scope in enumerate([None,'old-a','old-b']):
        row={'_id':ObjectId(),'roomNumber':str(101+index),'roomTypeId':str(kind),'status':'available'}
        if scope:row['_property_id']=scope
        db['rooms'].insert_one(row)
    return h,db


def test_all_own_historical_rooms_are_visible_without_secondary_scope(client):
    h,db=seeded(client)
    before=list(db['rooms'].find())
    for prefix in ['/hotel']:
        path=prefix+'/workspace/bootstrap/rooms'
        own=client.get(path,headers=h)
        assert own.status_code==200,own.text
        assert len(own.json()['items'])==3
        assert own.json()['scopeModel']=='hotel.business.v1' and own.json()['propertyId'] is None
        assert [r['id'] for r in client.get(path,headers=h|{'x-hotel-property-id':'unavailable-old-selector'}).json()['items']]==[r['id'] for r in own.json()['items']]
        assert client.get(path,headers=h|{'x-tenant-db':'foreign'}).status_code==403
    assert list(db['rooms'].find())==before
    listing=client.get('/hotel/property-listings',headers=h).json()
    assert listing['mode']=='business' and listing['items']==[] and not listing['canManage']
    assert client.post('/hotel/property-listings',headers=h,json={'name':'No new property'}).status_code==410
    assert client.put('/hotel/property-listings/old-a/assignments/someone',headers=h,json={}).status_code==410
    assert db['hotel_properties'].count_documents({})==2


def test_staff_business_permissions_work_without_property_assignment(client):
    from app.core.security import SessionContext,get_current_session
    h,db=seeded(client)
    tenant=client.get('/platform/tenant',headers=h).json()['tenants'][0]
    actor=SessionContext(user_id='synthetic-staff',email='staff@example.invalid',tenant_id=tenant['id'],
        tenant_slug='business-only-hotel',agency_id=None,role='staff',tenant_db_name=db.name,permissions=['hotel.rooms.read'])
    client.app.dependency_overrides[get_current_session]=lambda:actor
    try:
        assert client.get('/hotel/workspace/bootstrap/rooms').status_code==200
        assert client.put('/hotel/hotel-settings',json={'name':'Forbidden'}).status_code==403
        actor.permissions=[]
        assert client.get('/hotel/workspace/bootstrap/rooms').status_code==403
    finally:client.app.dependency_overrides.pop(get_current_session,None)


def test_historical_command_replays_preserve_ids_and_ambiguous_keys_fail_closed(client):
    from app.services.kalp_hotel.business_compatibility import command_identity
    from app.services.kalp_hotel.inventory_lock import inventory_lock
    from app.db.hotel_scope import property_scope,get_hotel_database,property_identity
    h,db=seeded(client)
    legacy=db.name+':property:old-a:command'
    db['hotel_finance_events'].insert_one({'_id':legacy,'_property_id':'old-a'})
    async def verify():
        motor=get_runtime_motor_database(get_settings(),database_name=db.name)
        assert await command_identity(motor,'hotel_finance_events',lambda name:name+':command')==legacy
        token=property_scope.set({'database':'unrelated-old-context','id':'old-a','legacy':False})
        try:
            assert property_identity(db.name)==db.name
            assert get_hotel_database(get_settings(),database_name=db.name).name==db.name
            async with inventory_lock(db.name):
                assert db['hotel_inventory_locks'].find_one({'_id':'inventory'})
        finally:property_scope.reset(token)
        db['hotel_finance_events'].insert_one({'_id':db.name+':property:old-b:command','_property_id':'old-b'})
        with pytest.raises(HTTPException) as error:
            await command_identity(motor,'hotel_finance_events',lambda name:name+':command')
        assert error.value.status_code==409
    asyncio.run(verify())


def test_business_profile_write_preserves_old_profile_records(client):
    h,db=seeded(client)
    for scope in ['old-a','old-b']:
        db['hotel_settings'].insert_one({'_id':ObjectId(),'_property_id':scope,'name':scope,'address':'Historical'})
    before=list(db['hotel_settings'].find())
    saved=client.put('/hotel/hotel-settings',headers=h,json={'name':'Business Hotel','address':'Business address'})
    assert saved.status_code==200,saved.text
    assert saved.json()['id']=='business'
    assert db['hotel_settings'].count_documents({})==3
    assert [db['hotel_settings'].find_one({'_id':row['_id']}) for row in before]==before
    assert client.get('/hotel/hotel-settings',headers=h).json()['name']=='Business Hotel'


def test_historical_configuration_preserves_identity_and_conflicts_are_explicit(client):
    from app.services.kalp_hotel.business_compatibility import singleton_record
    _, db = seeded(client)
    db['hotel_room_type_controls'].insert_one({'_id':'historic-config','_property_id':'old-a','revision':3,'selected':['suite']})
    async def verify():
        table=get_runtime_motor_database(get_settings(),database_name=db.name)['hotel_room_type_controls']
        saved=await singleton_record(table,db.name)
        assert saved['_id']=='historic-config' and saved['revision']==3
        db['hotel_room_type_controls'].insert_one({'_id':'another-config','_property_id':'old-b','revision':1})
        with pytest.raises(HTTPException) as error:
            await singleton_record(table,db.name)
        assert error.value.status_code==409
    asyncio.run(verify())


def test_travel_cancellation_reads_linked_business_history_without_property_catalog(client,monkeypatch):
    from types import SimpleNamespace
    from app.services import travel_cancellation as service
    _,db=seeded(client)
    db['hotel_properties'].delete_many({})
    db['travel_bookings'].insert_one({'_id':'trip','title':'Trip','status':'confirmed'})
    db['travel_hotel_allocation_plans'].insert_one({'_id':'plan','id':'plan','booking_id':'trip','hotel_id':'hotel','property_id':'retired-provenance','status':'reserved','reservation':{'group_id':'group','booking_ids':['stay']}})
    db['hotel_reservation_groups'].insert_one({'_id':'group','id':'group','bookingIds':['stay'],'travelBookingId':'trip','travelAllocationPlanId':'plan'})
    db['bookings'].insert_one({'_id':'stay','groupId':'group','status':'confirmed'})
    monkeypatch.setattr(service.allocations,'allocation_authority',lambda *args:None)
    session=SimpleNamespace(tenant_db_name=db.name,permissions=['travel.bookings.manage','hotel.reservations.manage'])
    async def verify():
        _,state=await service.load('trip',session,None)
        assert [row['_id'] for row in state['children']]==['stay']
        service.validate(state,session.permissions)
        db['hotel_reservation_groups'].update_one({'_id':'group'},{'$set':{'travelBookingId':'other-trip'}})
        with pytest.raises(HTTPException) as error:
            await service.load('trip',session,None)
        assert error.value.status_code==409
    asyncio.run(verify())
