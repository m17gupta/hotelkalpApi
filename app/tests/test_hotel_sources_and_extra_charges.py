from bson import ObjectId
from sqlalchemy import select
from app.tests.test_hotel_floor_settings import isolated_property_database, setup
from app.core.config import get_settings
from app.db.models import UserModel
from app.db.session import get_session_factory


def test_ota_catalog_activation_is_business_wide_and_unknown_providers_rejected(client):
    headers, db, _ = setup(client,'ota-business')
    with get_session_factory(get_settings().database_url)() as sql:
        sql.scalar(select(UserModel).where(UserModel.email=='ota-business@example.test')).istenantowner=True
        sql.commit()
    db['hotel_properties'].insert_many([{'_id':'a','name':'A','enabled':True},{'_id':'b','name':'B','enabled':True}])
    a=headers|{'x-hotel-property-id':'a'};b=headers|{'x-hotel-property-id':'b'}
    catalog=client.get('/hotel/booking-sources/ota-catalog',headers=a)
    assert catalog.status_code==200
    assert {'agoda','makemytrip','booking_com'}.issubset({p['id'] for p in catalog.json()['items']})
    assert client.post('/hotel/booking-sources',headers=a,json={'name':'Unknown OTA','category':'ota'}).status_code==422
    response=client.post('/hotel/booking-sources',headers=a,json={'name':'Agoda','category':'ota','otaProvider':'agoda'})
    assert response.status_code==201
    source=response.json()
    assert client.post('/hotel/booking-sources',headers=b,json={'name':'Agoda.com','category':'ota','otaProvider':'agoda'}).status_code==409
    assert db['hotel_booking_sources'].count_documents({})==1
    db['hotel_booking_sources'].insert_one({'_id':'legacy-agoda','name':'Agoda','category':'ota','active':True})
    assert client.put('/hotel/booking-sources',headers=b,json={'id':'legacy-agoda','name':'Agoda','category':'ota','active':False}).status_code==200
    assert db['hotel_booking_sources'].find_one({'_id':'legacy-agoda'})['active'] is False
    assert db['hotel_booking_sources'].find_one({'_id':source['id']})['active'] is True
    assert source['apiConnected'] is False
    assert source in client.get('/hotel/booking-sources',headers=b).json()['items']
    assert client.put('/hotel/booking-sources',headers=b,json={k:v for k,v in (source|{'active':False}).items() if k in {'id','name','category','active','otaProvider'}}).status_code==200
    assert client.get('/hotel/booking-sources',headers=a).json()['items'][0]['active'] is False
    other,other_db,_=setup(client,'ota-other')
    other_sources=client.get('/hotel/booking-sources',headers=other).json()['items']
    assert {row['id'] for row in other_sources} == {'builtin:ta','builtin:social','builtin:other'}
    assert all(row['otaProvider'] is None and row['active'] for row in other_sources)
    assert other_db['hotel_booking_sources'].count_documents({}) == 0
    assert source['id'] not in {row['id'] for row in other_sources}


def test_extra_guest_price_changes_quote_and_hash_but_not_saved_booking(client):
    headers,db,_=setup(client,'extra-nightly')
    created=client.post('/hotel/room-types',headers=headers,json={'roomName':'Deluxe','maxOccupancy':4,'defaultOccupancy':2,'basePrice':1000,'extraPersonPrice':200,'currency':'INR'})
    assert created.status_code==201
    kind=created.json()
    assert kind['extraPersonPrice']==200
    payload={'room_type_id':str(kind['id']),'check_in':'2026-12-01','check_out':'2026-12-04','adults':4,'children':0}
    response=client.post('/hotel/bookings/quote',headers=headers,json=payload)
    assert response.status_code==200
    quote=response.json()
    assert quote['baseRoomTotal']==3000 and quote['extraOccupancyTotal']==1200 and quote['roomTotal']==4200
    assert quote['extraGuests']==2
    normal=client.post('/hotel/bookings/quote',headers=headers,json=payload|{'adults':2}).json()
    assert normal['roomTotal']==3000 and normal['extraOccupancyTotal']==0
    assert normal['quoteHash']!=quote['quoteHash']
    mixed=client.post('/hotel/bookings/quote',headers=headers,json=payload|{'adults':2,'children':2}).json()
    assert mixed['roomTotal']==4200
    db['bookings'].insert_one({'_id':'historical','grandTotal':4200,'totalRoomCost':4200})
    assert client.put('/hotel/room-types',headers=headers,json={'id':kind['id'],'extraPersonPrice':300}).status_code==200
    changed=client.post('/hotel/bookings/quote',headers=headers,json=payload).json()
    assert changed['roomTotal']==4800 and changed['quoteHash']!=quote['quoteHash']
    assert db['bookings'].find_one({'_id':'historical'})['grandTotal']==4200
    for amount in [-1,0.001]:
        assert client.put('/hotel/room-types',headers=headers,json={'id':kind['id'],'extraPersonPrice':amount}).status_code==422


def test_booking_inventory_read_can_skip_finance_without_losing_property_scope(client,monkeypatch):
    headers,db,_=setup(client,'fast-inventory')
    db['bookings'].insert_one({'_id':'stay','guestName':'Fixture','status':'pending','checkIn':'2026-12-01','checkOut':'2026-12-02'})
    from app.services.kalp_hotel import payment_policy
    async def forbidden(*args,**kwargs):raise AssertionError('Inventory must not calculate finance')
    monkeypatch.setattr(payment_policy,'read',forbidden)
    result=client.get('/hotel/workspace/mobile/bookings',headers=headers,params={'includePayments':'false'})
    assert result.status_code==200
    assert len(result.json()['items'])==1 and 'paymentSummary' not in result.json()['items'][0]
