"""Hotel relationships on the shared media library; guest files use authenticated delivery."""
import time
from datetime import UTC,datetime
from uuid import uuid4
from bson import ObjectId,Binary
import cloudinary.uploader,cloudinary.utils
import httpx
from fastapi import APIRouter,Depends,File,Form,HTTPException,Request,UploadFile,Response
from app.core.hotel_access import require_hotel_business
from app.repositories.kalp_hotel.customers import get_by_id as guest_in_scope
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.repositories.kalp_hotel.compatibility import identity_filter
from app.api.routes.media.routes import _get_cloudinary_config
from app.db.mongo_serialization import serialize_mongo
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.concurrency import run_in_threadpool
import cloudinary.api

router=APIRouter(prefix='/hotel',dependencies=[Depends(require_hotel_business)])
def authority(session,category,write=False):
 required={'hotel.reservations.manage' if write else 'hotel.reservations.read'} if category=='customer' else {'hotel.finance.manage' if write else 'hotel.finance.read','hotel.reservations.read'} if category=='payment' else {'media.assets.manage' if write else 'media.assets.read'}
 if not required.issubset(set(session.permissions or [])):raise HTTPException(403,'This media category is not permitted.')
def database(session):return get_runtime_motor_database(get_settings(),database_name=session.tenant_db_name)
def public_record(doc):
 return serialize_mongo({key:value for key,value in doc.items() if key not in {'providerId','providerFormat','providerResourceType'}})|{'_id':str(doc['_id'])}

class CloudinaryConnection(BaseModel):
 model_config=ConfigDict(extra='forbid')
 cloudName:str=Field(min_length=1,max_length=100,pattern=r'^[a-zA-Z0-9_-]+$')
 apiKey:SecretStr
 apiSecret:SecretStr

def connection_authority(session):
 authority(session,'general',True)
 if 'hotel.properties.manage' not in (session.permissions or []):raise HTTPException(403,'Hotel settings management is required.')

@router.get('/connection')
async def connection_status(session=Depends(require_hotel_business)):
 authority(session,'general')
 db=database(session)
 from app.services.server_storage import count_server_storage_assets
 server_count = await count_server_storage_assets(db, session.tenant_slug or session.tenant_id)
 try:
  config=await _get_cloudinary_config(db)
  return {'provider':'cloudinary','configured':True,'cloudName':config['cloudName'],'location':'Cloudinary; separate business asset paths','privateDelivery':'Authenticated guest files','serverStorageCount':server_count}
 except HTTPException:
  return {'provider':'local','configured':True,'location':'Server Storage (default); files stored under business slug folder','privateDelivery':'Authorized API download','serverStorageCount':server_count}

@router.post('/connection/transfer')
async def transfer_hotel_media(session=Depends(require_hotel_business)):
 connection_authority(session)
 db=database(session)
 config=await _get_cloudinary_config(db)
 from app.services.server_storage import transfer_server_files_to_cloudinary
 return await transfer_server_files_to_cloudinary(db=db,tenant_slug=session.tenant_slug or session.tenant_id,cloudinary_config=config)

@router.put('/connection')
async def save_connection(payload:CloudinaryConnection,session=Depends(require_hotel_business)):
 connection_authority(session)
 if not payload.apiKey.get_secret_value().strip() or not payload.apiSecret.get_secret_value().strip():raise HTTPException(422,'Enter the account API key and secret.')
 from app.services.bizcred import _encrypt_value
 db=database(session)
 await db['business_media_credentials'].update_one({'_id':'cloudinary'},{'$unset':{'accountSourceDatabase':''},'$set':{'cloudName':payload.cloudName,'apiKey':_encrypt_value(payload.apiKey.get_secret_value()),'apiSecret':_encrypt_value(payload.apiSecret.get_secret_value()),'updatedAt':datetime.now(UTC),'updatedBy':session.user_id}},upsert=True)
 await db['audit_events'].insert_one({'action':'hotel.media.connection.saved','actorId':session.user_id,'at':datetime.now(UTC)})
 return await connection_status(session)

@router.post('/connection/test')
async def test_connection(session=Depends(require_hotel_business)):
 connection_authority(session)
 config=await _get_cloudinary_config(database(session))
 try:
  await run_in_threadpool(cloudinary.api.ping,cloud_name=config['cloudName'],api_key=config['apiKey'],api_secret=config['apiSecret'],timeout=10)
 except Exception:raise HTTPException(503,'Cloudinary connection test failed. Check account settings or provider availability.') from None
 return {'connected':True,'message':'Cloudinary authenticated successfully. No file was uploaded; account quota is managed in Cloudinary.'}

@router.get('/assets')
async def assets(category:str='general',session=Depends(require_hotel_business)):
 if category not in {'general','hotel','customer','payment'}:raise HTTPException(422,'Unknown media category.')
 authority(session,category)
 if category=='customer':
  from app.services.kalp_hotel.business_features import require_enabled
  await require_enabled(session.tenant_db_name,'guestUploads')
 query={'category':category} if category!='general' else {'category':{'$nin':['hotel','customer','payment']},'visibility':{'$ne':'private'}}
 rows=await database(session)['media'].find(query).sort('createdAt',-1).to_list(length=1000)
 if category=='customer':rows=[row for row in rows if await guest_in_scope(session.tenant_db_name,str(row.get('relatedId') or ''))]
 if category=='payment':
  from app.repositories.kalp_hotel.bookings import get_by_id
  rows=[row for row in rows if await get_by_id(session.tenant_db_name,str(row.get('relatedId') or ''))]
 return {'data':[public_record(row) for row in rows]}

@router.post('/assets',status_code=201)
async def upload(request:Request,file:UploadFile=File(...),category:str=Form('general'),related_id:str=Form(''),label:str=Form(''),document_type:str=Form(''),session=Depends(require_hotel_business)):
 if category not in {'general','hotel','customer','payment'}:raise HTTPException(422,'Unknown media category.')
 authority(session,category,True);db=database(session)
 if category=='customer':
  from app.services.kalp_hotel.business_features import require_enabled
  await require_enabled(session.tenant_db_name,'guestUploads')
 private=category in {'customer','payment'}
 if private or related_id:
  collection='customers' if category=='customer' else 'rooms'
  if category=='payment':
   from app.repositories.kalp_hotel.bookings import get_by_id
   related = await get_by_id(session.tenant_db_name, related_id) if related_id else None
  elif category=='customer':
   from app.repositories.kalp_hotel.customers import get_by_id
   related = await get_by_id(session.tenant_db_name, related_id) if related_id else None
  else: related = await db[collection].find_one(await identity_filter(db[collection],related_id)) if related_id else None
  if not related:
   raise HTTPException(422,'Choose an existing record in this hotel.')
 content=await file.read(10*1024*1024+1)
 if not content or len(content)>10*1024*1024:raise HTTPException(422,'File must be between 1 byte and 10 MB.')
 # Private guest files are deliberately limited to safe raster/PDF downloads.
 mime=file.content_type or 'application/octet-stream'
 if private and mime not in {'image/jpeg','image/png','application/pdf'}:raise HTTPException(422,'Private guest files accept JPEG, PNG or PDF.')
 if private:
  signatures={'image/jpeg':b'\xff\xd8\xff','image/png':b'\x89PNG\r\n\x1a\n','application/pdf':b'%PDF-'}
  if not content.startswith(signatures[mime]):raise HTTPException(422,'File contents do not match the selected file type.')
  if document_type=='Photo' and mime not in {'image/jpeg','image/png'}:raise HTTPException(422,'Guest photos require JPEG or PNG.')
 from app.services.server_storage import resolve_media_provider, save_tenant_file
 local=private and bool(getattr(related,'seed_batch_id',None))
 provider_kind, config = ('local', {}) if local else await resolve_media_provider(db, _get_cloudinary_config)
 if provider_kind == 'local':
  if private:
   mid=ObjectId()
   doc={'_id':mid,'filename':(label.strip() or file.filename or 'Asset')[:255],'category':category,'relatedId':related_id or None,'relatedType':'customer' if category=='customer' else 'booking' if category=='payment' else 'room' if related_id else 'hotel' if category=='hotel' else None,'visibility':'private','providerKind':'registered-database','type':mime,'size':len(content),'documentType':document_type.strip()[:80] or 'Unspecified document','createdAt':datetime.now(UTC),'createdBy':session.user_id}
   if category=='customer' and getattr(related,'seed_batch_id',None):doc.update(isTest=related.is_test,seedBatchId=related.seed_batch_id)
   await db['media_private_payloads'].insert_one({'_id':mid,'content':Binary(content)})
   await db['media'].insert_one(doc)
   await db['audit_events'].insert_one({'action':'hotel.media.upload','actorId':session.user_id,'mediaId':str(mid),'category':category,'at':datetime.now(UTC)})
   return {'data':public_record(doc)}
  ext = file.filename.split('.')[-1] if file.filename and '.' in file.filename else 'bin'
  raw_name = (label.strip() or (file.filename.rsplit('.', 1)[0] if file.filename and '.' in file.filename else file.filename) or 'Asset')[:255]
  saved = save_tenant_file(tenant_slug=session.tenant_slug or session.tenant_id, content=content, filename=raw_name, ext=ext, foldername=category, request=request, settings=get_settings())
  doc={'_id':ObjectId(),'filename':raw_name,'category':category,'relatedId':related_id or None,'relatedType':'room' if related_id else 'hotel' if category=='hotel' else None,'visibility':'public','providerKind':'server_storage','storagePath':saved['storagePath'],'url':saved['url'],'type':mime,'size':len(content),'createdAt':datetime.now(UTC),'createdBy':session.user_id}
  await db['media'].insert_one(doc)
  await db['audit_events'].insert_one({'action':'hotel.media.upload','actorId':session.user_id,'mediaId':str(doc['_id']),'category':category,'at':datetime.now(UTC)})
  return {'data':public_record(doc)}
 options={'cloud_name':config['cloudName'],'api_key':config['apiKey'],'api_secret':config['apiSecret'],'resource_type':'raw' if private else 'auto','type':'authenticated' if private else 'upload','public_id':f'kalp/{session.tenant_id}/{uuid4().hex}','overwrite':False}
 try: uploaded=cloudinary.uploader.upload(content,**options)
 except Exception:raise HTTPException(503,'Media provider upload is unavailable.') from None
 doc={'_id':ObjectId(),'filename':(label.strip() or file.filename or 'Asset')[:255],'category':category,'relatedId':related_id or None,'relatedType':'customer' if category=='customer' else 'booking' if category=='payment' else 'room' if related_id else 'hotel' if category=='hotel' else None,'visibility':'private' if private else 'public','type':mime,'size':len(content),'providerId':uploaded['public_id'],'providerFormat':uploaded.get('format',''),'providerResourceType':uploaded.get('resource_type','raw'),'createdAt':datetime.now(UTC),'createdBy':session.user_id}
 if not private:doc['url']=uploaded['secure_url']
 else:doc['documentType']=document_type.strip()[:80] or 'Unspecified document'
 await db['media'].insert_one(doc)
 await db['audit_events'].insert_one({'action':'hotel.media.upload','actorId':session.user_id,'mediaId':str(doc['_id']),'category':category,'at':datetime.now(UTC)})
 return {'data':public_record(doc)}

@router.get('/assets/{media_id}/content')
async def private_content(media_id:str,session=Depends(require_hotel_business)):
 db=database(session)
 if not ObjectId.is_valid(media_id):raise HTTPException(404,'Media not found.')
 doc=await db['media'].find_one({'_id':ObjectId(media_id),'visibility':'private'})
 if not doc:raise HTTPException(404,'Media not found.')
 authority(session,doc.get('category','customer'))
 if doc.get('category')=='customer':
  from app.services.kalp_hotel.business_features import require_enabled
  await require_enabled(session.tenant_db_name,'guestUploads')
 if doc.get('category')=='customer' and not await guest_in_scope(session.tenant_db_name,str(doc.get('relatedId') or '')):raise HTTPException(403,'Guest document does not belong to the selected property.')
 if doc.get('category')=='payment':
  from app.repositories.kalp_hotel.bookings import get_by_id
  if not await get_by_id(session.tenant_db_name,str(doc.get('relatedId') or '')):raise HTTPException(403,'Payment evidence does not belong to this property.')
 if doc.get('providerKind')=='registered-database':
  payload=await db['media_private_payloads'].find_one({'_id':doc['_id']})
  if not payload:raise HTTPException(404,'Private file not found.')
  await db['audit_events'].insert_one({'action':'hotel.media.read','actorId':session.user_id,'mediaId':media_id,'at':datetime.now(UTC)})
  return Response(bytes(payload['content']),media_type='application/octet-stream',headers={'Content-Disposition':'attachment; filename="private-hotel-asset"','Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
 config=await _get_cloudinary_config(db)
 url=cloudinary.utils.private_download_url(doc['providerId'],doc.get('providerFormat',''),type='authenticated',resource_type=doc.get('providerResourceType','raw'),expires_at=int(time.time())+60,cloud_name=config['cloudName'],api_key=config['apiKey'],api_secret=config['apiSecret'],secure=True)
 try:
  async with httpx.AsyncClient(timeout=30) as client:
   result=await client.get(url)
   result.raise_for_status()
 except Exception:raise HTTPException(503,'Private document is temporarily unavailable.') from None
 await db['audit_events'].insert_one({'action':'hotel.media.read','actorId':session.user_id,'mediaId':media_id,'at':datetime.now(UTC)})
 return Response(result.content,media_type='application/octet-stream',headers={'Content-Disposition':'attachment; filename="private-guest-document"','Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
