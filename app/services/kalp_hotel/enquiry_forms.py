"""Stable public enquiry links bound to the server-owned Hotel business."""
from contextlib import asynccontextmanager
from datetime import datetime, UTC
from hashlib import sha256
from urllib.parse import quote
from fastapi import HTTPException
from pymongo import ReturnDocument
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.repositories.platform import get_tenant_by_slug
from app.repositories.kalp_hotel import hotel_settings, meal_plans, room_types
from app.services.capabilities import enabled_verticals
from app.services.business_lifecycle import lifecycle_view

COLLECTION='hotel_enquiry_forms'

def database(name):
    return get_runtime_motor_database(get_settings(),database_name=name)

def key():
    # Hotel's selected business is its sole operational authority. Historical
    # property headers/context must not select a different enquiry destination.
    return 'business'

def url(slug,form_key):
    base=get_settings().public_api_url.rstrip('/')
    return f'{base}/enquiry/{quote(slug,safe="")}/{quote(form_key,safe="")}'

async def read(name,slug):
    record=await database(name)[COLLECTION].find_one({'_id':key(),'tenantSlug':slug})
    page=await database(name)['site_pages'].find_one({'slug':record['pageSlug'],'isPublished':True}) if record else None
    if page and (page.get('provenance') or {}).get('hotelEnquiryForm') != key(): page = None
    return {'enabled':bool(record and record.get('enabled') and page), 'formUrl':url(slug,key()) if record and page else None,
        'pageSlug':(record or {}).get('pageSlug'), 'name':'Enquiry'}

async def enable(name,slug,actor):
    from app.schemas.cms import PageCreate,PageBlock
    from app.services.kalp_hotel.business_features import require_enabled
    await require_enabled(name, 'cms')
    db=database(name); identity=key()
    # One named page per business. Never overwrite an existing unrelated page.
    page_slug='enquiry'
    page=await db['site_pages'].find_one({'slug':page_slug})
    if page and (page.get('provenance') or {}).get('hotelEnquiryForm')!=identity:
        raise HTTPException(409,'The Enquiry page name is already used. Rename that CMS page before enabling this form.')
    if not page:
        document=PageCreate(title={'en':'Enquiry','hi':'पूछताछ'},slug=page_slug,
            isPublished=True,status='published',provenance={'hotelEnquiryForm':identity},
            content=[PageBlock(type='hotel-enquiry',props={'formUrl':url(slug,identity),'headline':'Enquiry'})]).model_dump()
        await db['site_pages'].update_one({'_id':'hotel-enquiry:'+identity},{'$setOnInsert':document|{'createdAt':datetime.now(UTC),'updatedAt':datetime.now(UTC)}},upsert=True)
    elif not page.get('isPublished'):
        raise HTTPException(409,'Publish the Enquiry page in CMS before enabling its link.')
    await db['hotel_enquiry_limits'].create_index('expiresAt',expireAfterSeconds=0)
    await db[COLLECTION].update_one({'_id':identity},{'$set':{'enabled':True,'pageSlug':page_slug,
        'tenantSlug':slug,'scopeModel':'hotel.business.v1','updatedAt':datetime.now(UTC),'updatedBy':actor}},upsert=True)
    return await read(name,slug)

@asynccontextmanager
async def public_context(control,slug,identity):
    tenant=get_tenant_by_slug(control,slug)
    if not tenant or not tenant.mongo_db_name or 'hotel' not in enabled_verticals(tenant.vertical_packs):
        raise HTTPException(404,'Enquiry form not found.')
    if lifecycle_view(control, str(tenant.id))['status'] != 'active':
        raise HTTPException(404,'Enquiry form not found.')
    name=str(tenant.mongo_db_name);db=database(name)
    form=await db[COLLECTION].find_one({'_id':identity,'tenantSlug':slug,'enabled':True})
    if not form: raise HTTPException(404,'This enquiry form is unavailable.')
    page=await db['site_pages'].find_one({'slug':form['pageSlug'],'isPublished':True})
    if not page or (page.get('provenance') or {}).get('hotelEnquiryForm')!=identity:
        raise HTTPException(404,'This enquiry page is unavailable.')
    # Stored legacy identities remain URL aliases only after this same tenant
    # and publication binding validates. They do not partition business data.
    # Disabling CMS management does not unpublish an existing public page.
    yield name,tenant

async def options(name,business_name):
    profile=await hotel_settings.get_first(name)
    from app.services.kalp_hotel.business_features import enabled
    meals = await meal_plans.list_all(name) if await enabled(name, 'mealPlans') else []
    types = await room_types.list_all(name)
    return {'name':profile.name if profile and profile.name else business_name,
        'checkInTime':profile.check_in_time if profile else '11:00',
        'checkOutTime':profile.check_out_time if profile else '11:00',
        'meals':[{'id':str(row.id),'name':row.name} for row in meals if row.active and not row.is_test and not row.sample_data],
        'roomTypes':[{'id':str(row.id),'name':row.name} for row in types if not row.is_test and not row.sample_data]}

async def rate_limit(name,identity,address):
    from datetime import timedelta
    # Bounded fixed-window counters are re-used each day; no per-request logs or
    # customer details are stored. The socket peer is used, not untrusted XFF.
    now=datetime.now(UTC);minute=int(now.timestamp())//60
    bucket=sha256(f'{identity}:{address}:{minute%1440}'.encode()).hexdigest()
    coll=database(name)['hotel_enquiry_limits']
    await coll.update_one({'_id':bucket},{'$setOnInsert':{'minute':minute,'count':0}},upsert=True)
    await coll.update_one({'_id':bucket,'minute':{'$ne':minute}},{'$set':{'minute':minute,'count':0}})
    row=await coll.find_one_and_update({'_id':bucket},{'$inc':{'count':1},'$set':{'expiresAt':now+timedelta(days=2)}},return_document=ReturnDocument.AFTER)
    if row['count']>20:raise HTTPException(429,'Please wait a minute before sending another enquiry.')
