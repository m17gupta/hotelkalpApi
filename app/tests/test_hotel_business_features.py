"""Real routes, isolated tenant stores; no live toggles or payments."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.tests.test_hotel_bulk_booking import fixture
from app.tests.support import login
from app.services.kalp_hotel.business_features import require_manager


def admin(client, slug):
    return {'Authorization':'Bearer '+login(client,email='founder@kalpzero.com'), 'x-tenant-slug':slug}


def flip(client, headers, key, enabled):
    path='/hotel/business-features'
    current=client.get(path,headers=headers)
    assert current.status_code==200,current.text
    response=client.put(path+'/'+key,headers=headers,json={'enabled':enabled,'revision':current.json()['revision']})
    assert response.status_code==200,response.text
    assert response.json()['flags'][key] is enabled
    return response


def test_only_platform_admin_can_toggle_including_legacy_floor_endpoint(client):
    slug='features-authority';h,db,_,_=fixture(client,slug)
    assert client.put('/hotel/business-features/companies',headers=h,json={'enabled':False,'revision':0}).status_code==403
    assert client.put('/hotel/hotel-settings/floors',headers=h,json={'enabled':True,'expectedEnabled':False}).status_code==403
    assert db['business_feature_controls'].count_documents({})==0
    a=admin(client,slug);flip(client,a,'floors',True)
    assert client.get('/hotel/hotel-settings/floors',headers=h).json()['enabled'] is True
    with pytest.raises(HTTPException):require_manager(SimpleNamespace(role='platform_admin',role_context_role='tenant_admin'))


def test_platform_admin_switches_floors_without_a_higher_role(client, db_session):
    from app.tests.test_identity_review_20260911 import identity
    slug='features-canonical-admin';h,db,_,_=fixture(client,slug)
    _,headers=identity(client,db_session,'platform_admin',suffix='floor-control')
    headers['x-tenant-slug']=slug
    flip(client,headers,'floors',True)
    assert client.get('/hotel/hotel-settings/floors',headers=h).json()['enabled'] is True
    before=list(db['rooms'].find({}))
    flip(client,headers,'floors',False)
    assert client.get('/hotel/hotel-settings/floors',headers=h).json()['enabled'] is False
    assert list(db['rooms'].find({}))==before


def test_off_on_preserves_company_and_other_business_and_checks_revision(client):
    slug='features-company';h,db,_,_=fixture(client,slug)
    company={'_id':'synthetic-company','recordType':'organization','name':'Fixture Company','active':True,'revision':1}
    db['business_crm_contacts'].insert_one(deepcopy(company))
    a=admin(client,slug);flip(client,a,'companies',False)
    assert client.get('/hotel/workspace/mobile/companies',headers=h).status_code==403
    assert client.put('/hotel/workspace/mobile/companies/fixture',headers=h,json={}).status_code==403
    assert db['business_crm_contacts'].find_one({'_id':company['_id']})==company
    assert client.put('/hotel/business-features/companies',headers=a,json={'enabled':True,'revision':0}).status_code==409
    assert client.put('/hotel/business-features/missing',headers=a,json={'enabled':True,'revision':1}).status_code==422
    assert client.put('/hotel/business-features/companies',headers=a,json={'enabled':'false','revision':1}).status_code==422
    other,otherdb,_,_=fixture(client,'features-other')
    assert client.get('/hotel/business-features',headers=other).json()['flags']['companies'] is True
    assert otherdb['business_feature_controls'].count_documents({})==0
    flip(client,a,'companies',True)
    assert client.get('/hotel/workspace/mobile/companies',headers=h).json()['total']==1


def test_bulk_switch_blocks_quote_and_restores_without_touching_rooms(client):
    slug='features-bulk';h,db,body,_=fixture(client,slug);a=admin(client,slug)
    before=list(db['rooms'].find({}))
    flip(client,a,'bulkBooking',False)
    assert client.post('/hotel/reservation-groups/quote',headers=h,json=body).status_code==403
    assert client.get('/hotel/reservation-groups/capabilities',headers=h).json()['groupReservations'] is False
    assert list(db['rooms'].find({}))==before and db['bookings'].count_documents({})==0
    flip(client,a,'bulkBooking',True)
    assert client.post('/hotel/reservation-groups/quote',headers=h,json=body).status_code==200


def test_private_file_aliases_and_cms_management_are_blocked_without_deletion(client):
    slug='features-documents';h,db,_,_=fixture(client,slug);a=admin(client,slug)
    db['media'].insert_one({'_id':'fixture-file','category':'customer','visibility':'private','relatedId':'fixture-guest'})
    flip(client,a,'guestUploads',False)
    for path in ['/hotel/customers/profiles/fixture/files/fixture-file','/hotel/workspace/mobile/guests/fixture/files','/media/hotel/assets?category=customer']:
        assert client.get(path,headers=h).status_code==403,path
    assert client.post('/media/hotel/assets',headers=h,data={'category':'customer','related_id':'fixture-guest'},files={'file':('fixture.png',b'fixture','image/png')}).status_code==403
    assert db['media'].count_documents({})==1
    flip(client,a,'cms',False)
    assert client.get('/cms/features',headers=h).status_code==403
    assert client.get('/hotel/rooms',headers=h).status_code==200
    flip(client,a,'cms',True)


def test_kitchen_catalogue_filter_and_order_commands_cannot_bypass_toggle(client):
    slug='features-kitchen';h,db,_,_=fixture(client,slug);a=admin(client,slug)
    for kind in ('kitchen','service'):
        db['hotel_service_catalog'].insert_one({'_id':kind,'kind':kind,'name':'Fixture '+kind,'active':True})
        db['hotel_service_orders'].insert_one({'_id':kind,'lines':[{'kind':kind}], 'status':'open','revision':1})
    flip(client,a,'kitchen',False)
    result=client.get('/hotel/workspace/mobile/catalog',headers=h)
    assert result.status_code==200,result.text
    assert [row['kind'] for row in result.json()['items']]==['service']
    body={'requestKey':'fixture-order','bookingId':'fixture-booking','lines':[{'itemId':'kitchen','quantity':1}]}
    assert client.post('/hotel/workspace/mobile/orders/quote',headers=h,json=body).status_code==403
    assert client.post('/hotel/workspace/mobile/orders',headers=h,json=body).status_code==403
    assert client.put('/hotel/workspace/mobile/orders/kitchen/status',headers=h,json={'revision':1,'status':'done'}).status_code==403
    changed={'revision':1,'name':'Fixture changed','kind':'service','unit':'item','rateMinor':100,'currency':'INR'}
    assert client.put('/hotel/workspace/mobile/catalog/kitchen',headers=h,json=changed).status_code==403
    import asyncio
    from starlette.requests import Request
    from app.api.routes.kalp_hotel.business_features import guard
    request=Request({'type':'http','method':'GET','path':'/hotel/workspace/mobile/orders/kitchen','headers':[]})
    with pytest.raises(HTTPException) as denied:
        asyncio.run(guard(request,SimpleNamespace(tenant_db_name=db.name,permissions=['hotel.operations.read'])))
    assert denied.value.status_code==403
    assert db['hotel_service_catalog'].count_documents({})==2
    flip(client,a,'kitchen',True)
    assert client.get('/hotel/workspace/mobile/catalog',headers=h).json()['total']==2
