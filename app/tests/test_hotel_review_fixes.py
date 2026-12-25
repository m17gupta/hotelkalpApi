from datetime import date
from copy import deepcopy
from bson import ObjectId
from app.services.kalp_hotel.review_batch import make_batch
from app.services.kalp_hotel.starter_options import starter_sections
from app.services.kalp_hotel.finance_ledger import summarize
from app.tests.test_hotel_media_scope import setup

def test_six_month_batch_links_guest_inventory_invoices_and_simulated_finance():
    rows=make_batch('tenant-a',None,'hotel-a',date(2026,10,12),'hotel-review-2026-10-12-v1')
    assert len(rows['hotel_guests'])==10 and len(rows['bookings'])==20
    assert len(rows['hotel_invoices'])==16
    assert {b['checkIn'][:7] for b in rows['bookings']}=={'2026-05','2026-06','2026-07','2026-08','2026-09','2026-10'}
    guests={str(r['_id']) for r in rows['hotel_guests']};types={str(r['_id']) for r in rows['room_types']}
    for b in rows['bookings']:
        assert b['customerId'] in guests and b['roomTypeId'] in types
        assert b['checkIn']<= '2026-10-12' and b['checkIn']<b['checkOut']
        assert b['grandTotal']==b['totalRoomCost']+b['totalMealCost']
    for room in rows['rooms']:assert room['isActive'] is True
    for records in rows.values():
        for r in records:assert r['generatedForReview'] and r['seedBatchId'] and r['notificationsSuppressed']
    for invoice in rows['hotel_invoices']:
        events=[e for e in rows['hotel_finance_events'] if e['invoiceId']==invoice['_id']]
        result=summarize(invoice,events)
        assert result['invoiceMinor']==result['balanceMinor']+result['netPaidMinor']
        assert result['isTest'] and result['mode'] in ('simulation',None)
        assert 'NOT A TAX INVOICE' in invoice['html']
    again=make_batch('tenant-a',None,'hotel-a',date(2026,10,12),'hotel-review-2026-10-12-v1')
    assert rows==again
    other=make_batch('tenant-b',None,'hotel-a',date(2026,10,12),'hotel-review-2026-10-12-v1')
    assert {r['_id'] for r in rows['bookings']}.isdisjoint({r['_id'] for r in other['bookings']})

def test_starter_options_preserve_custom_and_existing_categories():
    current={'roomTypes':[{'id':'old-deluxe','room_name':' DELUXE ','base_price':9999},{'id':'custom','room_name':'Garden Family'}], 'bookingSources':[{'id':'old-phone','name':'Phone','active':False}]}
    before=deepcopy(current);once=starter_sections(current)
    assert current==before and once['roomTypes'][:2]==before['roomTypes']
    assert len(once['roomTypes'])==5 and len(once['bookingSources'])==3
    assert starter_sections(once)==once
    assert all(r.get('base_price')==0 for r in once['roomTypes'][2:])

def test_room_type_bootstrap_omits_large_images_and_protects_deletion(client):
    headers,db=setup(client,'hotel-review-metadata')
    identity=ObjectId();db['room_types'].insert_one({'_id':identity,'roomName':'Existing Deluxe','images':['data:image/png;base64,'+'a'*3_900_000]})
    response=client.get('/hotel/workspace/bootstrap/room-types',headers=headers)
    assert response.status_code==200,response.text[:200]
    assert len(response.content)<10000 and 'images' not in response.json()['items'][0]
    db['rooms'].insert_one({'_id':ObjectId(),'roomTypeId':str(identity),'roomNumber':'101'})
    assert client.delete('/hotel/room-types/'+str(identity),headers=headers).status_code==409
    assert db['room_types'].find_one({'_id':identity})

def test_test_batch_endpoint_rejects_business_admin_and_anonymous(client):
    headers,db=setup(client,'hotel-review-role')
    payload={'expectedTenantId':'wrong','expectedPropertyId':None,'anchor':'2026-10-12','confirmTestOnly':True}
    path='/hotel/workspace/test-batches/hotel-review-2026-10-12-v1'
    assert client.post(path,headers=headers,json=payload).status_code==403
    assert client.post(path,json=payload).status_code in (401,403)
    assert db['hotel_review_batches'].count_documents({})==0

def test_review_batch_persists_once_and_native_guest_document_invoice_ledger_work(client,monkeypatch):
    from types import SimpleNamespace
    from app.tests.support import login
    from app.core.config import get_settings
    from app.db.mongo import get_runtime_motor_database
    headers,db=setup(client,'hotel-review-lifecycle')
    # This in-memory adapter tests route/domain integration; deployed Mongo
    # transaction capability is verified separately before any live population.
    motor=get_runtime_motor_database(get_settings(),database_name=db.name)
    class Transaction:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        def start_transaction(self):return self
    async def start_session():return Transaction()
    motor.client=SimpleNamespace(start_session=start_session)
    collection_type=type(motor['bookings']);original=collection_type.insert_one
    async def insert(self,document,**kwargs):return await original(self,document)
    monkeypatch.setattr(collection_type,'insert_one',insert)
    platform=login(client,email='founder@kalpzero.com')
    scoped={'Authorization':'Bearer '+platform,'x-tenant-db':db.name,'x-tenant-slug':'hotel-review-lifecycle'}
    tenant=client.get('/hotel/workspace/bootstrap/bookings',headers=scoped).json()['tenantId']
    path='/hotel/workspace/test-batches/hotel-review-2026-10-12-v1'
    payload={'expectedTenantId':tenant,'expectedPropertyId':None,'anchor':'2026-10-12','confirmTestOnly':True}
    created=client.post(path,headers=scoped,json=payload)
    assert created.status_code==200,created.text
    assert client.post(path,headers=scoped,json=payload).json()==created.json()
    assert db['bookings'].count_documents({})==20
    assert client.get('/hotel/workspace/bootstrap/bookings',headers=headers).json()['total']==20
    projected=client.get('/hotel/workspace/analytics-data',headers=headers)
    assert projected.status_code==200,projected.text
    assert len(projected.json()['items'])==20 and len(projected.json()['finance'])==16
    guest=created.json()['entities']['hotel_guests'][0]
    assert client.get('/hotel/customers/'+guest,headers=headers).json()['seedBatchId']
    upload=client.post('/media/hotel/assets',headers=headers,data={'category':'customer','related_id':guest,'document_type':'TEST document - NOT VALID IDENTIFICATION','label':'TEST review document'},files={'file':('test-only.pdf',b'%PDF-TEST DOCUMENT - NOT VALID IDENTIFICATION','application/pdf')})
    assert upload.status_code==201,upload.text
    media=upload.json()['data'];assert media['visibility']=='private' and media['seedBatchId'] and 'url' not in media
    assert client.get('/media/hotel/assets/'+media['_id']+'/content',headers=headers).status_code==200
    assert client.get('/media/hotel/assets/'+media['_id']+'/content').status_code in (401,403)
    booking=created.json()['entities']['hotel_invoices'][0]
    invoice=client.get('/hotel/booking-invoices/'+booking,headers=headers).json()
    ledger=client.get('/hotel/finance-ledger/'+booking,headers=headers).json()
    assert invoice['seedBatchId'] and ledger['summary']['isTest'] and ledger['summary']['mode']=='simulation'
    unsafe={'mode':'recorded','method':'bank','kind':'receipt','amount_minor':100,'currency':'INR','reference':'NO-REAL-FUNDS','reason':'Test denial','request_key':'test-denial-123','source_hash':invoice['sourceHash'],'expected_revision':ledger['summary']['revision']}
    assert client.post('/hotel/finance-ledger/'+booking,headers=headers,json=unsafe).status_code==403


def test_review_batch_reuses_inventory_and_avoids_existing_stays():
    types=[{'_id':ObjectId(),'roomName':'Deluxe','basePrice':3000}]
    rooms=[{'_id':ObjectId(),'roomNumber':'101','roomTypeId':str(types[0]['_id'])}]
    existing=[{'roomNumber':'101','checkIn':'2026-05-01','checkOut':'2026-05-08','status':'confirmed'}]
    rows=make_batch('tenant-a',None,'hotel-a',date(2026,10,12),'hotel-review-existing',types,rooms,existing)
    assert rows['rooms']==[]
    assert not any(r['roomName']=='Deluxe' for r in rows['room_types'])
    committed=existing+[b for b in rows['bookings'] if b['status'] not in ('cancelled','no-show')]
    for i,a in enumerate(committed):
        for b in committed[i+1:]:assert not (a['roomNumber']==b['roomNumber'] and a['checkIn']<b['checkOut'] and a['checkOut']>b['checkIn'])
    assert all(not b.get('isTest') and not b.get('sampleData') and b['seedBatchId'] for b in rows['bookings'])


def test_business_administrator_can_manage_categories_within_own_business(client):
    headers,db=setup(client,'hotel-review-admin-access')
    for name in ('Deluxe','Suite'):
        created=client.post('/hotel/room-types',headers=headers,json={'room_name':name,'max_occupancy':2,'base_price':2000,'currency':'INR'})
        assert created.status_code==201,created.text
        identity=created.json()['id']
        edited=client.put('/hotel/room-types',headers=headers,json={'id':identity,'room_name':name+' category'})
        assert edited.status_code==200,edited.text
    assert client.get('/hotel/room-types',headers=headers).status_code==200
    assert client.get('/hotel/workspace/configuration/starter-options',headers=headers).status_code==200
    assert client.get('/hotel/room-types',headers=headers|{'x-tenant-db':'foreign'}).status_code==403
    assert client.get('/hotel/bookings',headers=headers|{'x-hotel-property-id':'foreign'}).status_code==200


def test_restricted_staff_permissions_are_enforced_by_hotel_api(client):
    from app.core.security import SessionContext,get_current_session
    headers,db=setup(client,'hotel-review-staff-access')
    me=client.get('/auth/me',headers=headers).json()
    tenant=client.get('/hotel/workspace/bootstrap/bookings',headers=headers).json()['tenantId']
    # Controlled server fixture; no production account or role is modified.
    session=SessionContext(user_id=me['id'],email=me['email'],tenant_id=tenant,tenant_slug='hotel-review-staff-access',tenant_db_name=db.name,agency_id=None,role='staff',permissions=['hotel.reservations.read'])
    client.app.dependency_overrides[get_current_session]=lambda:session
    try:
        assert client.get('/hotel/bookings',headers=headers).status_code==200
        analytics=client.get('/hotel/workspace/analytics-data',headers=headers)
        assert analytics.status_code==200 and analytics.json()['finance'] is None
        for path in ('/hotel/room-types','/hotel/booking-invoices','/media/hotel/assets?category=customer'):
            assert client.get(path,headers=headers).status_code==403,path
        assert client.post('/hotel/workspace/configuration/starter-options',headers=headers).status_code==403
        assert client.post('/hotel/bookings',headers=headers,json={}).status_code==403
        assert client.post('/hotel/workspace/test-batches/hotel-review-forbidden',headers=headers,json={'expectedTenantId':tenant,'expectedPropertyId':None,'anchor':'2026-10-12','confirmTestOnly':True}).status_code==403
    finally:client.app.dependency_overrides.pop(get_current_session,None)


def test_hotel_workspace_capabilities_works_without_property_header_for_hotel_admin(client):
    from sqlalchemy import select
    from app.core.config import get_settings
    from app.db.models import TenantModel, UserModel
    from app.db.session import get_session_factory
    headers, db = setup(client, 'hotel-capabilities-multi-prop')
    with get_session_factory(get_settings().database_url)() as sql:
        user = sql.scalar(select(UserModel).where(UserModel.email == 'hotel-capabilities-multi-prop@example.test'))
        user.role = 'hotel_admin'
        user.istenantowner = False
        sql.add(TenantModel(
            id='other-hotel-tenant',
            agency_id='kalpzero-agency',
            slug='other-hotel-tenant',
            display_name='Other Hotel',
            infra_mode='local',
            vertical_packs='hotel',
            mongo_db_name='kp_other_hotel_tenant',
        ))
        sql.commit()
    db['hotel_properties'].insert_many([
        {'_id': 'prop-1', 'name': 'Property 1', 'enabled': True},
        {'_id': 'prop-2', 'name': 'Property 2', 'enabled': True},
    ])
    mobile_headers = {
        'Authorization': headers['Authorization'],
        'X-Tenant-Slug': 'hotel-capabilities-multi-prop',
        'X-Kalp-Client': 'kalptree-mobile',
    }
    cap = client.get('/hotel/workspace/capabilities', headers=mobile_headers)
    assert cap.status_code == 200, cap.text
    assert cap.json()['scopeModel'] == 'hotel.business.v1'
    assert cap.json()['bootstrapVersion'] == 2
    assert cap.json()['propertySelectionRequired'] is False
    assert cap.json()['roomAttributes'] is True
    assert cap.json()['bookingSourceCategories'] is True

    for path in (
        '/hotel/business-features',
        '/hotel/workspace/mobile/summary',
        '/hotel/workspace/calendar-context',
        '/hotel/workspace/booking-sources',
        '/hotel/workspace/mobile/bookings',
        '/hotel/workspace/bootstrap/rooms',
        '/hotel/rooms',
        '/hotel/bookings',
    ):
        resp = client.get(path, headers=mobile_headers)
        assert resp.status_code == 200, (path, resp.status_code, resp.text)

    props = client.get('/hotel/property-listings', headers=mobile_headers)
    assert props.status_code == 200, props.text
    assert props.json()['items'] == []
    assert props.json()['scopeModel'] == 'hotel.business.v1'
    assert props.json()['propertySelectionRequired'] is False
    assert db['hotel_properties'].count_documents({}) == 2

    # Disabled-only properties still resolve cleanly at business scope without X-Hotel-Property-Id.
    db['hotel_properties'].update_many({}, {'$set': {'enabled': False}})
    assert client.get('/hotel/workspace/mobile/summary', headers=mobile_headers).status_code == 200
    assert client.get('/hotel/business-features', headers=mobile_headers).status_code == 200

    # Strict tenant isolation and unauthorized access remain enforced.
    other_tenant_headers = {**mobile_headers, 'X-Tenant-Slug': 'other-hotel-tenant'}
    for path in ('/hotel/business-features', '/hotel/workspace/capabilities', '/hotel/workspace/mobile/summary'):
        assert client.get(path, headers=other_tenant_headers).status_code == 403, path
        assert client.get(path, headers={'X-Tenant-Slug': 'hotel-capabilities-multi-prop'}).status_code == 401, path
    # Retired property selectors do not change the authenticated business scope.
    assert client.get('/hotel/workspace/mobile/summary', headers=mobile_headers | {'x-hotel-property-id': 'foreign'}).status_code == 200
