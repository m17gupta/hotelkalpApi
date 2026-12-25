from copy import deepcopy
from datetime import date
from decimal import Decimal
from bson import ObjectId
from app.tests.test_hotel_floor_settings import setup
from app.services.kalp_hotel.rate_calendar import effective_night

PATH='/hotel/pricing-rules'

def test_legacy_discounts_are_reference_until_explicitly_enabled_for_quotes():
    rule={'id':'legacy','type':'long_stay','label':'Long stay','threshold':7,'unit':'nights','discount':-20,'enabled':True}
    assert effective_night(Decimal('2000'),date(2026,12,4),2,[rule])==(Decimal('2000'),None)
    automatic=rule|{'applicationMode':'automatic','adjustmentMode':'percent','adjustmentValue':-20}
    assert effective_night(Decimal('2000'),date(2026,12,4),2,[automatic])[0]==1600
    assert effective_night(Decimal('2000'),date(2026,12,4),2,[automatic|{'enabled':False}])[0]==2000

def test_pricing_editor_create_retry_revision_conflict_delete_and_scope(client,monkeypatch):
    from app.db import mongo
    from app.services.kalp_hotel import planning_calendar
    monkeypatch.setattr(planning_calendar,'get_hotel_database',mongo.get_runtime_motor_database)
    h,db,_=setup(client,'pricing-editor')
    other,_,_=setup(client,'pricing-editor-other')
    kind=ObjectId(); db['room_types'].insert_one({'_id':kind,'roomName':'Suite','basePrice':2000,'currency':'INR','maxOccupancy':2})
    booking={'_id':ObjectId(),'roomTypeId':str(kind),'grandTotal':1234,'status':'confirmed'}
    db['bookings'].insert_one(deepcopy(booking))
    body={'room_type_id':str(kind),'type':'schedule','label':'Weekend','threshold':0,'unit':'night','discount':0,'application_mode':'automatic','adjustment_mode':'percent','adjustment_value':20,'weekdays':[5,6],'request_key':'synthetic-price-rule'}
    result=client.post(PATH,headers=h,json=body)
    assert result.status_code==201,result.text
    row=result.json(); assert row['revision']==1
    assert client.post(PATH,headers=h,json=body).json()['id']==row['id']
    assert db['pricing_rules'].count_documents({})==1
    assert client.post(PATH,headers=other,json=body).status_code==422
    listing=client.get(PATH,headers=h).json()
    assert listing['contractVersion']=='hotel.pricing-rules.v2' and listing['actions']['manage'] is True
    patch={'id':row['id'],'expected_revision':1,'adjustment_value':30,'end_date':'2026-12-31','start_date':'2026-12-01'}
    updated=client.put(PATH+'/'+row['id'],headers=h,json=patch)
    assert updated.status_code==200,updated.text
    assert updated.json()['revision']==2
    assert client.put(PATH+'/'+row['id'],headers=h,json=patch).json()['revision']==2
    assert client.put(PATH+'/'+row['id'],headers=h,json=patch|{'adjustment_value':40}).status_code==409
    assert client.put(PATH+'/'+row['id'],headers=h,json=patch|{'expected_revision':2,'end_date':'2026-11-01'}).status_code==422
    assert client.delete(PATH+'/'+row['id'],headers=h,params={'expected_revision':1}).status_code==409
    assert client.delete(PATH+'/'+row['id'],headers=h,params={'expected_revision':2}).json()['deleted'] is True
    assert client.delete(PATH+'/'+row['id'],headers=h,params={'expected_revision':2}).json()['deleted'] is True
    assert db['bookings'].find_one({'_id':booking['_id']})==booking
