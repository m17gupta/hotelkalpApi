from bson import ObjectId
import pytest
from sqlalchemy import select
from app.tests.test_hotel_floor_settings import isolated_property_database, setup
from app.core.config import get_settings
from app.core.security import SessionContext, get_current_session
from app.db.models import UserModel
from app.db.session import get_session_factory

PATH = '/hotel/hotel-settings/amenities'
OPTIONS = '/hotel/amenities/options'


@pytest.fixture(autouse=True)
def scoped_catalogue(isolated_property_database, monkeypatch):
    from app.db.hotel_scope import get_hotel_database
    from app.repositories.kalp_hotel import amenities, room_types
    monkeypatch.setattr(amenities, 'get_runtime_motor_database', get_hotel_database)
    monkeypatch.setattr(room_types, 'get_runtime_motor_database', get_hotel_database)


def test_amenities_save_separately_preserve_legacy_and_reject_stale_updates(client):
    headers, db, _ = setup(client, 'amenity-save')
    custom = ObjectId()
    db['amenities'].insert_one({'_id':custom,'name':'Library'})
    db['hotel_settings'].insert_one({'_id':ObjectId(),'name':'Sample Hotel','amenityIds':['Old garden']})
    options = client.get(OPTIONS, headers=headers)
    assert options.status_code == 200, options.text
    rows = {row['value']:row for row in options.json()['items']}
    assert 'Wi-Fi (Free)' in rows and str(custom) in rows['Library']['aliases']
    assert client.get(PATH, headers=headers).json() == {'selected':['Old garden'],'revision':0}
    selected = ['Old garden','Swimming Pool',str(custom)]
    saved = client.put(PATH, headers=headers, json={'selected':selected,'revision':0})
    assert saved.status_code == 200, saved.text
    assert client.get(PATH, headers=headers).json() == {'selected':selected,'revision':1}
    assert db['hotel_settings'].find_one({})['name'] == 'Sample Hotel'
    assert client.put(PATH, headers=headers, json={'selected':[],'revision':0}).status_code == 409
    for invalid in [['unknown new amenity'], ['Swimming Pool','Swimming Pool'], ['']]:
        assert client.put(PATH, headers=headers, json={'selected':invalid,'revision':1}).status_code == 422
    room_path=PATH+'?kind=room'
    assert client.get(room_path,headers=headers).json()=={'selected':[],'revision':0}
    assert client.get(OPTIONS+'?kind=room&activeOnly=true',headers=headers).json()['items']==[]
    assert client.post('/hotel/room-types',headers=headers,json={'roomName':'Disabled','amenityIds':['Wi-Fi (Free)']}).status_code==422
    assert client.put(room_path,headers=headers,json={'selected':['Wi-Fi (Free)','Air Conditioning',str(custom)],'revision':0}).status_code==200
    active=client.get(OPTIONS+'?kind=room&activeOnly=true',headers=headers).json()['items']
    assert {row['value'] for row in active}=={'Wi-Fi (Free)','Air Conditioning','Library'}
    assert 'Swimming Pool' not in {row['value'] for row in client.get(OPTIONS+'?kind=room',headers=headers).json()['items']}
    assert 'Minibar' not in {row['value'] for row in client.get(OPTIONS+'?kind=hotel',headers=headers).json()['items']}
    assert client.put(room_path,headers=headers,json={'selected':['Swimming Pool'],'revision':1}).status_code==422
    created = client.post('/hotel/room-types', headers=headers, json={'roomName':'Deluxe','amenityIds':['Wi-Fi (Free)']})
    assert created.status_code == 201, created.text
    room_type = created.json()
    assert room_type['amenityIds'] == ['Wi-Fi (Free)']
    assert client.get(PATH, headers=headers).json()['selected'] == selected
    assert client.put('/hotel/room-types', headers=headers, json={'id':room_type['id'],'amenityIds':[str(custom),'Air Conditioning']}).status_code == 200
    assert client.get('/hotel/room-types/'+room_type['id'], headers=headers).json()['amenityIds'] == [str(custom),'Air Conditioning']
    assert client.put('/hotel/room-types', headers=headers, json={'id':room_type['id'],'amenityIds':['unknown new amenity']}).status_code == 422
    assert client.put(room_path,headers=headers,json={'selected':[],'revision':1}).status_code==200
    assert client.get(OPTIONS+'?kind=room&activeOnly=true',headers=headers).json()['items']==[]
    assert client.put('/hotel/room-types',headers=headers,json={'id':room_type['id'],'roomName':'Renamed','amenityIds':[str(custom),'Air Conditioning']}).status_code==200
    assert client.post('/hotel/room-types',headers=headers,json={'roomName':'New','amenityIds':['Air Conditioning']}).status_code==422
    assert client.get(PATH,headers=headers).json()['selected']==selected


def test_amenities_are_property_scoped_and_do_not_accept_foreign_catalogue(client):
    headers, db, _ = setup(client, 'amenity-properties')
    with get_session_factory(get_settings().database_url)() as sql:
        sql.scalar(select(UserModel).where(UserModel.email=='amenity-properties@example.test')).istenantowner=True
        sql.commit()
    db['hotel_properties'].insert_many([{'_id':'a','name':'A','enabled':True},{'_id':'b','name':'B','enabled':True}])
    custom = ObjectId()
    db['amenities'].insert_one({'_id':custom,'_property_id':'a','name':'Private garden'})
    a, b = headers|{'x-hotel-property-id':'a'}, headers|{'x-hotel-property-id':'b'}
    assert any(row['value']=='Private garden' for row in client.get(OPTIONS,headers=a).json()['items'])
    assert any(row['value']=='Private garden' for row in client.get(OPTIONS,headers=b).json()['items'])
    assert client.put(PATH,headers=a,json={'selected':[str(custom)],'revision':0}).status_code==200
    assert client.get(PATH,headers=b).json()=={'selected':[str(custom)],'revision':1}
    assert client.put(PATH,headers=b,json={'selected':[str(custom)],'revision':0}).status_code==409
    assert client.get(PATH,headers=headers|{'x-hotel-property-id':'foreign'}).status_code==200
    other,_,_=setup(client,'amenity-other')
    assert client.get(PATH,headers=other).json()=={'selected':[],'revision':0}


def test_staff_cannot_change_amenities_even_with_legacy_manage_grants(client):
    headers, _, name=setup(client,'amenity-roles')
    tenant=client.get('/platform/tenant',headers=headers).json()['tenants'][0]
    session=SessionContext(user_id='fixture-reader',email='fixture@example.invalid',tenant_id=tenant['id'],tenant_slug='amenity-roles',agency_id=None,role='tenant_staff',tenant_db_name=name,permissions=['hotel.properties.read','hotel.properties.manage'])
    client.app.dependency_overrides[get_current_session]=lambda:session
    try:
        assert client.get(OPTIONS).status_code==200
        assert client.put(PATH,json={'selected':['Swimming Pool'],'revision':0}).status_code==403
        assert client.post('/hotel/room-types',json={'roomName':'Unauthorized','amenityIds':[]}).status_code==403
        session.role='hotel_housekeeping'
        assert client.get(OPTIONS).status_code==403
        assert client.get(PATH).status_code==403
    finally:
        client.app.dependency_overrides.pop(get_current_session,None)
