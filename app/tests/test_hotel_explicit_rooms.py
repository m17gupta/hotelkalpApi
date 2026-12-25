"""Synthetic HTTP room-number commands; never connect to a real hotel's data."""
from copy import deepcopy
from bson import ObjectId
from app.tests.test_hotel_floor_settings import setup

PATH='/hotel/rooms/range'

def test_explicit_numbers_are_atomic_duplicate_safe_and_retry_same_ids(client, transactional_mongo):
    headers,db,_=setup(client,'explicit-rooms')
    kind=ObjectId()
    db['room_types'].insert_one({'_id':kind,'roomName':'Suite','basePrice':2000,'currency':'INR','maxOccupancy':3,'defaultOccupancy':2})
    body={'start':'301','count':4,'numbers':['301','303','307','310'],'create_only':True,'metadata':{'room_type_id':str(kind),'readiness':'Ready'}}
    response=client.post(PATH+'/preview',headers=headers,json=body)
    assert response.status_code==200,response.text
    preview=response.json()
    assert preview['createCount']==4 and preview['updateCount']==0
    command=body|{'request_key':'explicit-test-retry','preview_hash':preview['previewHash']}
    saved=client.post(PATH,headers=headers,json=command)
    assert saved.status_code==200,saved.text
    assert saved.json()['confirmedCount']==4
    assert client.post(PATH,headers=headers,json=command).json()==saved.json()
    assert db['rooms'].count_documents({})==4
    before=list(db['rooms'].find({}))
    duplicate=body|{'start':'301','count':2,'numbers':['301','399']}
    assert client.post(PATH+'/preview',headers=headers,json=duplicate).status_code==409
    assert list(db['rooms'].find({}))==before
    for labels in [['A','a'],['ROOM NUMBER'],['301']*51]:
        rejected=body|{'start':labels[0],'count':len(labels),'numbers':labels}
        assert client.post(PATH+'/preview',headers=headers,json=rejected).status_code==422
    alphabetic=body|{'start':'CABIN-A','count':1,'numbers':['CABIN-A']}
    assert client.post(PATH+'/preview',headers=headers,json=alphabetic).status_code==200
    other,other_db,_=setup(client,'explicit-other')
    assert client.post(PATH+'/preview',headers=other,json=alphabetic).status_code==422
    assert other_db['rooms'].count_documents({})==0

def test_room_retirement_preserves_booking_history_and_unused_delete_is_idempotent(client, monkeypatch):
    from app.db import mongo
    from app.services.kalp_hotel import planning_calendar
    monkeypatch.setattr(planning_calendar,'get_hotel_database',mongo.get_runtime_motor_database)
    headers,db,_=setup(client,'room-retirement')
    kind,linked,unused=ObjectId(),ObjectId(),ObjectId()
    db['room_types'].insert_one({'_id':kind,'roomName':'Suite','basePrice':2000,'currency':'INR','maxOccupancy':3})
    db['rooms'].insert_many([{'_id':identity,'roomNumber':number,'roomTypeId':str(kind),'isActive':True} for identity,number in [(linked,'301'),(unused,'302')]])
    history={'_id':ObjectId(),'roomNumber':'301','status':'checked_out','checkIn':'2026-01-01','checkOut':'2026-01-02','grandTotal':2100}
    db['bookings'].insert_one(deepcopy(history))
    response=client.post(f'/hotel/rooms/{linked}/retire',headers=headers)
    assert response.status_code==200,response.text
    assert response.json()['outcome']=='inactive'
    assert db['rooms'].find_one({'_id':linked})['isActive'] is False
    assert db['bookings'].find_one({'_id':history['_id']})==history
    for _ in range(2):
        response=client.post(f'/hotel/rooms/{unused}/retire',headers=headers)
        assert response.status_code==200 and response.json()['outcome']=='deleted'
    assert db['rooms'].count_documents({})==1
