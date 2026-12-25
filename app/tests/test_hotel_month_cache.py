from datetime import datetime,UTC
from bson import ObjectId
from app.tests.test_hotel_floor_settings import setup
from app.services.kalp_hotel import planning_calendar

def test_month_snapshot_matches_day_counts_and_excludes_private_data(client,monkeypatch):
    from app.db import mongo
    monkeypatch.setattr(planning_calendar,'get_hotel_database',mongo.get_runtime_motor_database)
    h,db,_=setup(client,'month-snapshot')
    db['hotel_settings'].insert_one({'_id':'settings','timezone':'Asia/Kolkata'})
    db['rooms'].insert_one({'roomNumber':'101','isActive':True})
    db['bookings'].insert_many([
        {'roomNumber':'101','status':'confirmed','checkIn':'2026-12-30','checkOut':'2027-01-02','createdAt':datetime(2026,12,4,20,tzinfo=UTC),'guestPhone':'PRIVATE','grandTotal':2000},
        {'room_number':'101','status':'cancelled','check_in':'2026-12-05','check_out':'2026-12-06','created_at':datetime(2026,12,4,20,tzinfo=UTC)},
        {'isTest':True,'checkIn':'2026-12-05','checkOut':'2026-12-06'},
        {'roomNumber':'101','status':'confirmed','checkIn':'2026-12-12','check_out':'2026-12-14'},
        {'room_number':'101','status':'confirmed','check_in':'2026-12-15','checkOut':'2026-12-16'},
    ])
    path='/hotel/pricing-rules/planner'
    response=client.get(path+'/month-bookings',headers=h,params={'start':'2026-12-01'})
    assert response.status_code==200,response.text
    data=response.json();assert data['complete'] and len(data['items'])==4 and len(data['days'])==31
    assert 'PRIVATE' not in response.text
    for target in ['2026-12-05','2026-12-12','2026-12-15','2026-12-30','2026-12-31']:
        day=client.get(path+'/day',headers=h,params={'date':target}).json()
        assert next(r['counts'] for r in data['days'] if r['date']==target)==day['counts']
    assert next(r for r in data['days'] if r['date']=='2026-12-05')['counts']['created']==2
    other,_,_=setup(client,'month-other')
    assert client.get(path+'/month-bookings',headers=other,params={'start':'2026-12-01'}).json()['items']==[]
