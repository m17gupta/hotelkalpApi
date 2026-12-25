from bson import ObjectId
import pytest
from app.tests.support import login, provision_tenant
from app.core.config import get_settings
from app.core.security import SessionContext, get_current_session
from app.db.mongo import get_runtime_mongo_database, build_runtime_database_name

PATH = '/hotel/hotel-settings/floors'


@pytest.fixture(autouse=True)
def isolated_property_database(client, monkeypatch):
    # Keep the real property-scope wrapper while binding every imported resolver
    # to this test's in-memory store (the broad legacy fixture bypasses wrappers).
    from app.db import mongo, hotel_scope
    from app.api.routes.kalp_hotel import properties
    from app.repositories.kalp_hotel import hotel_settings
    from app.services.kalp_hotel import inventory_lock
    monkeypatch.setattr(hotel_scope, 'raw_database', mongo.get_runtime_motor_database)
    monkeypatch.setattr(properties, 'get_runtime_motor_database', mongo.get_runtime_motor_database)
    monkeypatch.setattr(hotel_settings, 'get_runtime_motor_database', hotel_scope.get_hotel_database)
    monkeypatch.setattr(inventory_lock, 'get_runtime_motor_database', hotel_scope.get_hotel_database)


def setup(client, slug):
    provision_tenant(client, tenant_slug=slug, vertical_packs=['hotel'], bypass_onboarding_gate=True)
    token = login(client, email=slug+'@example.test', tenant_slug=slug)
    name = build_runtime_database_name(get_settings(), tenant_slug=slug)
    db = get_runtime_mongo_database(get_settings(), database_name=name)
    return {'Authorization': 'Bearer '+token}, db, name


def platform_manager(slug):
    # Feature toggles remain platform-governed; this is an isolated test principal.
    from sqlalchemy import select
    from app.db.session import get_session_factory
    from app.db.models import UserModel
    with get_session_factory(get_settings().database_url)() as sql:
        user=sql.scalar(select(UserModel).where(UserModel.email==slug+'@example.test'))
        user.role='platform_admin'
        sql.commit()


def test_legacy_floor_setting_defaults_off_and_preserves_assignments(client):
    headers, db, _ = setup(client, 'floor-legacy')
    platform_manager('floor-legacy')
    settings_id, room_id = ObjectId(), ObjectId()
    db['hotel_settings'].insert_one({'_id':settings_id,'name':'Fixture Hotel','address':'Original address'})
    db['rooms'].insert_one({'_id':room_id,'roomNumber':'101','floor':'1','status':'occupied'})
    before = db['rooms'].find_one({'_id':room_id})
    assert client.get(PATH, headers=headers).json() == {'supported':True,'enabled':False}
    for old, new in [(False,True),(True,False)]:
        response = client.put(PATH, headers=headers, json={'enabled':new,'expectedEnabled':old})
        assert response.status_code == 200, response.text
        assert client.get(PATH, headers=headers).json()['enabled'] is new
        assert db['rooms'].find_one({'_id':room_id}) == before
    assert db['hotel_settings'].count_documents({}) == 1
    assert db['hotel_settings'].find_one({'_id':settings_id})['name'] == 'Fixture Hotel'
    assert client.put(PATH, headers=headers, json={'enabled':False,'expectedEnabled':True}).status_code == 409
    assert client.put(PATH, headers=headers, json={'enabled':'yes','expectedEnabled':False}).status_code == 422
    assert client.put(PATH, headers=headers, json={'enabled':True,'expectedEnabled':False,'propertyId':'foreign'}).status_code == 422


def test_floor_settings_are_business_wide_and_preserve_legacy_profile(client):
    headers, db, _ = setup(client, 'floor-properties')
    platform_manager('floor-properties')
    from sqlalchemy import select
    from app.db.session import get_session_factory
    from app.db.models import UserModel
    assert get_settings().database_url == 'sqlite:///:memory:'
    with get_session_factory(get_settings().database_url)() as sql:
        user=sql.scalar(select(UserModel).where(UserModel.email=='floor-properties@example.test'))
        user.istenantowner=True
        sql.commit()
    db['hotel_properties'].insert_many([
        {'_id':'a','name':'Property A','enabled':True,'includesLegacyRecords':True},
        {'_id':'b','name':'Property B','enabled':True},
    ])
    db['hotel_settings'].insert_one({'_id':ObjectId(),'name':'Legacy Property','useFloors':True})
    a, b = headers|{'x-hotel-property-id':'a'}, headers|{'x-hotel-property-id':'b'}
    response=client.get(PATH,headers=a)
    assert response.status_code == 200,response.text
    assert response.json()['enabled'] is True
    assert client.get(PATH,headers=b).json()['enabled'] is True
    response=client.put(PATH,headers=b,json={'enabled':True,'expectedEnabled':True})
    assert response.status_code == 200,response.text
    assert db['business_feature_controls'].find_one({'_id':'hotel'})['flags']['floors'] is True
    assert client.put(PATH,headers=a,json={'enabled':False,'expectedEnabled':True}).status_code == 200
    assert client.get(PATH,headers=b).json()['enabled'] is False
    assert client.get(PATH,headers=a).json()['enabled'] is False
    assert client.get(PATH,headers=headers|{'x-hotel-property-id':'foreign'}).status_code == 200
    assert client.put(PATH,headers=b|{'x-tenant-db':'foreign'},json={'enabled':False,'expectedEnabled':True}).status_code == 403


def test_room_reader_can_read_but_not_change_floor_policy(client):
    headers, _, name = setup(client, 'floor-permissions')
    tenant = client.get('/platform/tenant',headers=headers).json()['tenants'][0]
    session=SessionContext(user_id='fixture-reader',email='fixture@example.invalid',tenant_id=tenant['id'],tenant_slug='floor-permissions',agency_id=None,role='staff',tenant_db_name=name,permissions=['hotel.rooms.read'])
    client.app.dependency_overrides[get_current_session]=lambda:session
    try:
        assert client.get(PATH).status_code == 200
        assert client.put(PATH,json={'enabled':True,'expectedEnabled':False}).status_code == 403
        assert client.get('/hotel/hotel-settings').status_code == 403
        session.permissions=[]
        assert client.get(PATH).status_code == 403
    finally:
        client.app.dependency_overrides.pop(get_current_session,None)
    assert client.get(PATH).status_code in (401,403)
