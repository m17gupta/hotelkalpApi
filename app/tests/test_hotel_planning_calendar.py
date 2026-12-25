from copy import deepcopy
from datetime import date
import asyncio
from bson import ObjectId
from app.tests.test_hotel_floor_settings import setup
from app.services.kalp_hotel import planning_calendar as service

PATH='/hotel/pricing-rules/planner'

def test_national_calendar_shared_and_country_specific():
    service.country_year.cache_clear()
    india,notice=service.festivals('IN',date(2026,12,1),date(2027,6,1))
    assert any(x['date']=='2027-01-26' for x in india)
    assert all('2026-12-01'<=x['date']<'2027-06-01' for x in india)
    assert service.country_code('India')=='IN' and service.country_code('Croatia')=='HR'
    service.festivals('IN',date(2026,12,1),date(2027,6,1))
    assert service.country_year.cache_info().hits>=2
    assert service.festivals(None,date(2026,12,1),date(2027,6,1))[0]==[]

def test_calendar_rates_retry_conflict_isolation_and_booking_price_preserved(client,monkeypatch):
    from app.db import mongo
    monkeypatch.setattr(service,'get_hotel_database',mongo.get_runtime_motor_database)
    headers,db,_=setup(client,'planner-one')
    other,other_db,_=setup(client,'planner-two')
    kind=ObjectId()
    db['hotel_settings'].insert_one({'_id':'business','country':'India','city':'Test city','timezone':'Asia/Kolkata'})
    db['room_types'].insert_one({'_id':kind,'roomName':'Deluxe','basePrice':2000,'extraPersonPrice':300,'currency':'INR','defaultOccupancy':2,'maxOccupancy':3})
    booking={'_id':ObjectId(),'roomTypeId':str(kind),'roomNumber':'101','checkIn':'2026-12-20','checkOut':'2026-12-22','status':'confirmed','totalRoomCost':4000,'baseQuote':{'roomTotal':4000}}
    db['bookings'].insert_one(deepcopy(booking))
    response=client.get(PATH,headers=headers,params={'start':'2026-12-01'})
    assert response.status_code==200,response.text
    data=response.json(); assert data['country']=='IN'
    cell=next(x for x in data['roomTypes'][0]['days'] if x['date']=='2026-12-20')
    assert cell['rate']==2000 and cell['extraPersonPrice']==300 and cell['lockedBookings'] is None
    assert data['actions']=={'editRates':True,'editProfile':True}
    stats=client.get(PATH+'/day',headers=headers,params={'date':'2026-12-20'})
    assert stats.status_code==200,stats.text
    assert stats.json()['counts']['arrivals']==1 and stats.json()['counts']['staying']==1
    listing=client.get(PATH+'/day/bookings',headers=headers,params={'date':'2026-12-20','kind':'staying'}).json()
    assert listing['total']==1 and listing['items'][0]['roomNumber']=='101'
    assert 'guestPhone' not in listing['items'][0]
    body={'room_type_id':str(kind),'date':'2026-12-20','rate':3500,'extra_person_price':600,'currency':'INR','revision':0,'label':'Festival'}
    one=client.put(PATH+'/rate',headers=headers,json=body)
    assert one.status_code==200,one.text
    assert client.put(PATH+'/rate',headers=headers,json=body).json()['item']['id']==one.json()['item']['id']
    assert db['pricing_rules'].count_documents({})==1
    assert client.put(PATH+'/rate',headers=headers,json=body|{'rate':3600}).status_code==409
    assert client.put(PATH+'/rate',headers=other,json=body).status_code==404
    changed=client.get(PATH,headers=headers,params={'start':'2026-12-01'}).json()
    assert next(x for x in changed['roomTypes'][0]['days'] if x['date']=='2026-12-20')['rate']==3500
    assert next(x for x in changed['roomTypes'][0]['days'] if x['date']=='2026-12-20')['extraPersonPrice']==600
    from app.services.kalp_hotel.base_quote import quote
    from app.db.mongo import build_runtime_database_name
    from app.core.config import get_settings
    quoted=asyncio.run(quote(build_runtime_database_name(get_settings(),tenant_slug='planner-one'),{'room_type_id':str(kind),'check_in':'2026-12-20','check_out':'2026-12-22','adults':3}))
    assert quoted['extraOccupancyTotal']==900 and quoted['baseRoomTotal']==5500
    assert db['room_types'].find_one({'_id':kind})['defaultOccupancy']==2
    assert db['bookings'].find_one({'_id':booking['_id']})==booking

    note={'id':'test-event-1234','date':'2026-12-20','title':'Local event','note':'Hotel only','revision':0}
    assert client.put(PATH+'/note',headers=headers,json=note).status_code==200
    assert client.get(PATH,headers=other,params={'start':'2026-12-01'}).json()['notes']==[]
    assert client.put(PATH+'/rate',headers=headers,json=body|{'rate':None,'revision':1,'label':''}).status_code==200
    cleared=client.get(PATH,headers=headers,params={'start':'2026-12-01'}).json()
    assert next(x for x in cleared['roomTypes'][0]['days'] if x['date']=='2026-12-20')['rate']==2000
    assert db['bookings'].find_one({'_id':booking['_id']})==booking


def test_nonadmins_cannot_write_even_with_manage_grants(client,monkeypatch):
    from app.core.security import SessionContext,get_current_session
    from app.db import mongo
    monkeypatch.setattr(service,'get_hotel_database',mongo.get_runtime_motor_database)
    headers,_,name=setup(client,'planner-role')
    tenant=client.get('/platform/tenant',headers=headers).json()['tenants'][0]
    session=SessionContext(user_id='fixture',email='fixture@example.invalid',tenant_id=tenant['id'],tenant_slug='planner-role',agency_id=None,role='hotel_accountant',tenant_db_name=name,permissions=['hotel.rooms.read','hotel.rooms.manage','hotel.properties.manage','hotel.finance.read','hotel.finance.manage','hotel.reservations.read'])
    client.app.dependency_overrides[get_current_session]=lambda:session
    try:
        read=client.get(PATH,params={'start':'2026-12-01'})
        assert read.status_code==200 and read.json()['actions']=={'editRates':False,'editProfile':False}
        for method,path,payload in [('PUT',PATH+'/rate',{}),('POST','/hotel/rooms',{}),('PUT','/hotel/room-types',{}),('POST','/hotel/floors',{}),('PUT','/hotel/hotel-settings',{'city':'Elsewhere'})]:
            assert client.request(method,path,json=payload).status_code==403
        session.permissions=[]
        assert client.get(PATH,params={'start':'2026-12-01'}).status_code==403
    finally:client.app.dependency_overrides.pop(get_current_session,None)


def test_occupancy_spokes_count_stays_not_arrivals_and_fail_on_ambiguous_rooms():
    start=date(2026,12,1);end=date(2026,12,4)
    rooms=[{'roomNumber':str(n),'isActive':True} for n in range(1,21)]
    booking={'roomNumber':'1','checkIn':'2026-12-01','checkOut':'2026-12-03','status':'confirmed'}
    result=service.occupancy_days(rooms,[booking],start,end)
    assert result['available'] and [d['booked'] for d in result['days']]==[1,1,0]
    assert all(d['total']==20 for d in result['days'])
    assert not service.occupancy_days(rooms+[rooms[0]],[booking],start,end)['available']

def test_calendar_denies_foreign_scope_and_invalid_price(client,monkeypatch):
    headers,db,_=setup(client,'planner-denied')
    assert client.get(PATH,headers=headers|{'x-tenant-db':'foreign'},params={'start':'2026-12-01'}).status_code==403
    for amount in [-1,0,1.001]:
        assert client.put(PATH+'/rate',headers=headers,json={'room_type_id':'missing','date':'2026-12-20','currency':'INR','rate':amount,'revision':0}).status_code==422


def test_research_uses_canonical_hotel_profile_and_preserves_governed_ai_job(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from fastapi import HTTPException
    from app.api.routes.kalp_hotel import planning_calendar as route
    calls = []
    profile = {'country': 'India', 'city': 'Canonical city', 'timezone': 'Asia/Kolkata'}
    async def canonical(name):
        calls.append(('profile', name))
        return profile
    def create_job(body, key):
        calls.append(('job', body, key))
        return {'id': 'fixture-job', 'status': 'queued'}
    monkeypatch.setattr(service, 'hotel_profile', canonical)
    payload = route.ResearchWrite(start=date(2026, 12, 8), connectionId='owned-connection', model='fixture-model')
    session = SimpleNamespace(tenant_db_name='registered-fixture')
    svc = SimpleNamespace(create_job=create_job)
    result = asyncio.run(route.research(payload, 'same-idempotency-key', session, svc))
    assert result == {'id': 'fixture-job', 'status': 'queued'}
    assert calls[0] == ('profile', 'registered-fixture')
    _, body, key = calls[1]
    assert key == 'same-idempotency-key' and body.purpose == 'hotel.events.research'
    assert body.connectionId == 'owned-connection' and body.billingSource == 'provider'
    assert 'Canonical city' in body.prompt and '"country": "IN"' in body.prompt
    profile['city'] = ''
    with pytest.raises(HTTPException) as error:
        asyncio.run(route.research(payload, 'another-key', session, svc))
    assert error.value.status_code == 422 and len([call for call in calls if call[0] == 'job']) == 1
