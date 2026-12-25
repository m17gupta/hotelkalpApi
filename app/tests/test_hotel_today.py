"""Today counts booking creation separately from arrival and occupancy."""
from datetime import datetime, UTC
from bson import ObjectId
from sqlalchemy import select
from app.tests.test_hotel_floor_settings import isolated_property_database, setup
from app.core.config import get_settings
from app.db.session import get_session_factory
from app.db.models import UserModel


def test_today_created_bookings_include_future_stays_and_respect_local_day_and_property(client):
    headers, db, _ = setup(client, 'today-created')
    with get_session_factory(get_settings().database_url)() as sql:
        sql.scalar(select(UserModel).where(UserModel.email=='today-created@example.test')).istenantowner=True
        sql.commit()
    db['hotel_properties'].insert_many([{'_id':'a','name':'A','enabled':True}, {'_id':'b','name':'B','enabled':True}])
    db['hotel_settings'].insert_one({'_id':ObjectId(),'_property_id':'a','name':'A','timezone':'Asia/Kolkata'})
    def stay(key, created, **extra):
        return {'_id':key,'_property_id':'a','guestName':key,'checkIn':'2026-12-01','checkOut':'2026-12-02',
                'status':'pending','roomNumber':'101','createdAt':created,'updatedAt':created,**extra}
    start=datetime(2026,11,2,18,30,tzinfo=UTC)
    end=datetime(2026,11,3,18,30,tzinfo=UTC)
    db['bookings'].insert_many([
        stay('future-stay',start),stay('cancelled',start,status='cancelled'),
        stay('yesterday',datetime(2026,11,2,18,29,tzinfo=UTC)),stay('tomorrow',end),
        stay('sample',start,isTest=True),stay('other-property',start,_property_id='b'),
        stay('arriving',datetime(2026,11,1,tzinfo=UTC),checkIn='2026-11-03',status='confirmed')])
    scoped=headers|{'x-hotel-property-id':'a'}
    result=client.get('/hotel/workspace/mobile/summary',headers=scoped,params={'day':'2026-11-03'})
    assert result.status_code==200
    assert result.json()['metrics']['bookingsCreated']==3
    assert result.json()['metrics']['arrivals']==1
    rows=client.get('/hotel/workspace/mobile/bookings',headers=scoped,params={'createdDay':'2026-11-03'}).json()
    assert rows['total']==3 and {row['id'] for row in rows['items']}=={'future-stay','cancelled','other-property'}
    assert client.get('/hotel/workspace/mobile/summary',headers=headers|{'x-hotel-property-id':'foreign'}).status_code==200
