from bson import ObjectId
from app.tests.support import login,provision_tenant
from app.core.config import get_settings
from app.db.mongo import get_runtime_mongo_database,build_runtime_database_name
from app.api.routes.media import hotel
import httpx
from fastapi import HTTPException

def setup(client,slug='hotel-media-contract'):
 # This helper can first load inside a running test; resolve the current
 # fixture's function instead of retaining that test's patched import.
 from app.db.mongo import get_runtime_mongo_database
 provision_tenant(client,tenant_slug=slug,vertical_packs=['hotel'],bypass_onboarding_gate=True)
 token=login(client,email=slug+'@example.test',tenant_slug=slug)
 db=get_runtime_mongo_database(get_settings(),database_name=build_runtime_database_name(get_settings(),tenant_slug=slug))
 return {'Authorization':'Bearer '+token},db

def test_guest_media_private_delivery_and_gallery_exclusion(client,monkeypatch):
 headers,db=setup(client)
 guest=ObjectId();db['customers'].insert_one({'_id':guest,'firstName':'Fixture','lastName':'Only'})
 async def config(_):return {'cloudName':'test','apiKey':'test','apiSecret':'test'}
 monkeypatch.setattr(hotel,'_get_cloudinary_config',config)
 def upload(content,**options):
  assert options['type']=='authenticated' and options['resource_type']=='raw'
  return {'public_id':'private/test-file','format':'pdf','resource_type':'raw','secure_url':'https://provider.invalid/must-not-leak'}
 monkeypatch.setattr(hotel.cloudinary.uploader,'upload',upload)
 result=client.post('/media/hotel/assets',headers=headers,data={'category':'customer','related_id':str(guest)},files={'file':('fixture.pdf',b'%PDF-test-only','application/pdf')})
 assert result.status_code==201,result.text
 asset=result.json()['data'];mid=asset['_id']
 assert asset['visibility']=='private' and 'url' not in asset and 'providerId' not in asset
 assert client.get('/media/',headers=headers).json()['data']==[]
 assert client.patch('/media/'+mid,headers=headers,json={'foldername':'public'}).status_code==404
 assert client.put('/media/'+mid,headers=headers,data={'name':['x'],'altText':['x'],'foldername':['public']}).status_code==404
 assert client.delete('/media/'+mid,headers=headers).status_code==404
 assert client.post('/hotel/gallery',headers=headers,json={'media_asset_id':mid}).status_code==422
 assert client.get('/media/hotel/assets/'+mid+'/content').status_code in [401,403]
 assert client.get('/media/hotel/assets/'+mid+'/content',headers=headers|{'x-tenant-db':'foreign'}).status_code==403
 async def download(self,url,**kwargs):return httpx.Response(200,content=b'fixture-only',request=httpx.Request('GET',url))
 monkeypatch.setattr(httpx.AsyncClient,'get',download)
 fetched=client.get('/media/hotel/assets/'+mid+'/content',headers=headers)
 assert fetched.status_code==200 and fetched.content==b'fixture-only'
 assert fetched.headers['cache-control']=='private, no-store' and 'location' not in fetched.headers
 assert db['audit_events'].count_documents({'action':'hotel.media.read'})==1

def test_hotel_media_requires_related_customer_and_scope(client):
 headers,db=setup(client,'hotel-media-bounds')
 result=client.post('/media/hotel/assets',headers=headers,data={'category':'customer','related_id':str(ObjectId())},files={'file':('fixture.png',b'not-real-pii','image/png')})
 assert result.status_code==422
 assert db['media'].count_documents({})==0
 assert client.get('/media/hotel/assets?category=customer').status_code in [401,403]

def test_hotel_shell_referer_resolves_slug_without_bypassing_scope(client):
 headers,db=setup(client,'hotel-referrer')
 response=client.get('/platform/tenant',headers=headers|{'Referer':'http://localhost:5177/hotel-admin/hotel-referrer/dashboard'})
 assert response.status_code==200,response.text
 assert client.get('/hotel/bookings',headers=headers|{'Referer':'http://localhost:5177/hotel-admin/foreign/dashboard'}).status_code==403

def test_local_provider_private_photo_persists_without_public_url(client,monkeypatch):
 headers,db=setup(client,'hotel-local-photo')
 guest=ObjectId();db['customers'].insert_one({'_id':guest,'firstName':'Synthetic'})
 db['business_blueprints'].insert_one({'document_key':'blueprint','payload':{'mediaConfiguration':{'selectedProvider':'local'}}})
 async def unavailable(_):raise HTTPException(400,'No cloud provider')
 monkeypatch.setattr(hotel,'_get_cloudinary_config',unavailable)
 png=b'\x89PNG\r\n\x1a\nsynthetic-test-only'
 result=client.post('/media/hotel/assets',headers=headers,data={'category':'customer','related_id':str(guest),'document_type':'Photo'},files={'file':('photo.png',png,'image/png')})
 assert result.status_code==201,result.text
 doc=result.json()['data'];assert doc['documentType']=='Photo' and 'url' not in doc
 assert client.get('/media/hotel/assets/'+doc['_id']+'/content',headers=headers).content==png
 assert client.get('/media/',headers=headers).json()['data']==[]
 bad=client.post('/media/hotel/assets',headers=headers,data={'category':'customer','related_id':str(guest)},files={'file':('bad.png',b'<html>not-image</html>','image/png')})
 assert bad.status_code==422


def test_cloudinary_settings_keep_secrets_server_side_and_test_without_upload(client,monkeypatch):
 headers,db=setup(client,'hotel-connection-settings')
 response=client.put('/media/hotel/connection',headers=headers,json={'cloudName':'fixture-cloud','apiKey':'fixture-key','apiSecret':'fixture-secret'})
 assert response.status_code==200,response.text
 assert response.json()['configured'] is True
 assert 'fixture-key' not in response.text and 'fixture-secret' not in response.text
 stored=db['business_media_credentials'].find_one({'_id':'cloudinary'})
 assert stored['apiSecret']!='fixture-secret' and stored['apiKey']!='fixture-key'
 status=client.get('/media/hotel/connection',headers=headers)
 assert status.json()['cloudName']=='fixture-cloud' and 'apiSecret' not in status.text
 def ping(**kwargs):
  assert kwargs['cloud_name']=='fixture-cloud' and kwargs['api_secret']=='fixture-secret'
  return {'status':'ok'}
 monkeypatch.setattr(hotel.cloudinary.api,'ping',ping)
 assert client.post('/media/hotel/connection/test',headers=headers).json()['connected'] is True
 assert db['media'].count_documents({})==0
 assert client.put('/media/hotel/connection',headers=headers|{'x-tenant-db':'foreign'},json={'cloudName':'other','apiKey':'x','apiSecret':'x'}).status_code==403
 assert client.get('/media/hotel/connection').status_code in [401,403]


def test_operator_shared_account_link_keeps_credentials_out_of_business_response(client):
 headers,db=setup(client,'hotel-linked-account')
 settings=get_settings()
 source=get_runtime_mongo_database(settings,database_name='isolated_source_cloud')
 from app.services.bizcred import _encrypt_value
 source['business_media_credentials'].insert_one({'_id':'cloudinary','cloudName':'shared-fixture','apiKey':_encrypt_value('fixture-key'),'apiSecret':_encrypt_value('fixture-secret')})
 db['business_media_credentials'].insert_one({'_id':'cloudinary','accountSourceDatabase':'isolated_source_cloud'})
 response=client.get('/media/hotel/connection',headers=headers)
 assert response.status_code==200 and response.json()['cloudName']=='shared-fixture'
 assert 'fixture-secret' not in response.text and 'accountSourceDatabase' not in response.text
 assert client.put('/media/hotel/connection',headers=headers,json={'cloudName':'x','apiKey':'x','apiSecret':'x','accountSourceDatabase':'foreign'}).status_code==422


def test_guest_document_clerk_does_not_require_hotel_settings_management(client,monkeypatch):
 from app.core.security import SessionContext,get_current_session
 headers,db=setup(client,'hotel-document-clerk')
 directory=client.get('/platform/tenant',headers=headers).json()
 tenant=directory['tenants'][0]
 session=SessionContext(user_id='synthetic-clerk',email='clerk@example.invalid',tenant_id=tenant['id'],tenant_slug='hotel-document-clerk',agency_id=None,role='staff',tenant_db_name=build_runtime_database_name(get_settings(),tenant_slug='hotel-document-clerk'),permissions=['hotel.reservations.read','hotel.reservations.manage','media.assets.read','media.assets.manage'])
 guest=ObjectId();db['customers'].insert_one({'_id':guest,'firstName':'Synthetic'})
 db['business_blueprints'].insert_one({'document_key':'blueprint','payload':{'mediaConfiguration':{'selectedProvider':'local'}}})
 async def unavailable(_):raise HTTPException(400,'Local provider')
 monkeypatch.setattr(hotel,'_get_cloudinary_config',unavailable)
 client.app.dependency_overrides[get_current_session]=lambda:session
 try:
  response=client.post('/media/hotel/assets',data={'category':'customer','related_id':str(guest)},files={'file':('synthetic.pdf',b'%PDF-test-only','application/pdf')})
  assert response.status_code==201,response.text
  assert client.get('/media/hotel/assets/'+response.json()['data']['_id']+'/content').status_code==200
  assert client.put('/media/hotel/connection',json={'cloudName':'x','apiKey':'x','apiSecret':'x'}).status_code==403
  session.permissions=['hotel.reservations.read','media.assets.read']
  assert client.post('/media/hotel/assets',data={'category':'customer','related_id':str(guest)},files={'file':('synthetic.pdf',b'%PDF-test-only','application/pdf')}).status_code==403
 finally:client.app.dependency_overrides.pop(get_current_session,None)
