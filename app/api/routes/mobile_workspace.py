"""Bounded mobile projections of canonical business records. Reads never seed data."""
import re
from typing import Literal
from datetime import date
from pydantic import BaseModel, ConfigDict, Field, field_validator
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session
from app.core.security import get_current_session
from app.core.config import get_settings
from app.db.session import get_db_session
from app.db.models import TenantModel
from app.db.mongo import get_runtime_motor_database
from app.services.business_profile import COUNTRIES, CURRENCIES, profile_country, profile_description, profile_options, validate_timezone
from app.services.mobile_business_profile import BusinessProfilePatch, patch_profile

router = APIRouter(prefix='/mobile',tags=['Mobile business workspace'])

def context(session=Depends(get_current_session), control:Session=Depends(get_db_session)):
    if not session.user_id or not session.tenant_id or session.tenant_id=='platform_control': raise HTTPException(403,'Select an authorized business.')
    tenant=control.get(TenantModel,session.tenant_id)
    if not tenant or not tenant.mongo_db_name or tenant.mongo_db_name!=session.tenant_db_name: raise HTTPException(403,'Business database does not match your membership.')
    return session,tenant,get_runtime_motor_database(get_settings(),database_name=tenant.mongo_db_name)

def require(session, permission):
    if permission not in (session.permissions or []): raise HTTPException(403,'Your role does not allow this business section.')

def public(row):
    return jsonable_encoder({**{key:value for key,value in row.items() if key!='_id'},'id':str(row.get('id') or row.get('_id'))},custom_encoder={ObjectId:str})

@router.get('/business')
async def business(response:Response, scope=Depends(context)):
    session,tenant,db=scope
    require(session,'publishing.blueprints.read')
    response.headers['Cache-Control']='private, no-store'
    row=await db['business_blueprints_v2'].find_one({'tenant.id':str(tenant.id)},{'business':1,'localization':1,'metadata.blueprintVersion':1}) or {}
    profile=row.get('business') or {}
    contact=profile.get('contact') or {}
    legal=profile.get('legal') or {}
    localization = row.get('localization') or row.get('payload',{}).get('localization') or {}
    return {'name':profile.get('name') or tenant.display_name,'legalName':profile.get('legalName') or '',
        'description':profile_description(profile),
        'version':row.get('metadata',{}).get('blueprintVersion'),
        'registrationCountry':profile_country(profile, localization),
        'businessType':profile.get('businessType') or tenant.business_type or tenant.vertical_packs,
        'industry':profile.get('industry') or '',
        'contact':{key:contact[key] for key in ('email','phone','website','googleMapsUrl','address','addressLine1','addressLine2','city','state','country','postalCode') if isinstance(contact.get(key),(str,int))},
        'locations':[{key:item[key] for key in ('name','address','addressLine1','addressLine2','city','state','country','postalCode','mapUrl') if isinstance(item.get(key),(str,int))} for item in (profile.get('locations') or [])[:50] if isinstance(item,dict)] if isinstance(profile.get('locations'),list) else [],
        'legal':{key:legal[key] for key in ('gstin','taxId','registrationNumber','msme','udyam') if isinstance(legal.get(key),(str,int))},
        'localization':{key:value for key,value in (row.get('localization') or row.get('payload',{}).get('localization') or {}).items() if key in {'country','defaultCurrency','defaultLanguage','timezone','dateFormat'}},
        'profileConfigured':bool(profile), 'profileEditMode':'partial', 'publicProfileFields':True}


@router.patch('/business')
def patch_business(payload: BusinessProfilePatch, response: Response, scope=Depends(context)):
    session, tenant, _ = scope
    require(session, 'publishing.blueprints.manage')
    from app.db.mongo import get_runtime_mongo_database
    db = get_runtime_mongo_database(get_settings(), database_name=tenant.mongo_db_name)
    response.headers['Cache-Control'] = 'private, no-store'
    return patch_profile(db, tenant, session.user_id, payload)


class BusinessEdit(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    version: int = Field(ge=1)
    name: str = Field(min_length=2, max_length=255)
    legalName: str = Field(min_length=2, max_length=255)
    registrationCountry: str = Field(pattern=r'^[A-Z]{2}$')
    email: str = Field(min_length=3, max_length=255)
    phone: str = Field(min_length=5, max_length=60)
    addressLine1: str = Field(min_length=2, max_length=255)
    addressLine2: str = Field(default='', max_length=255)
    city: str = Field(min_length=1, max_length=120)
    state: str = Field(default='', max_length=120)
    postalCode: str = Field(default='', max_length=30)
    taxId: str = Field(default='', max_length=80)
    defaultCurrency: str | None = Field(default=None, pattern=r'^[A-Z]{3}$')
    timezone: str | None = Field(default=None, max_length=100)
    dateFormat: Literal["DD/MM/YYYY", "MM/DD/YYYY", "YYYY-MM-DD", "DD MMM YYYY"] | None = None

    @field_validator('registrationCountry')
    @classmethod
    def country_code(cls, value):
        if value not in COUNTRIES: raise ValueError('Choose a supported country.')
        return value

    @field_validator('defaultCurrency')
    @classmethod
    def currency_code(cls, value):
        if value is not None and value not in CURRENCIES: raise ValueError('Choose a supported currency.')
        return value

    @field_validator('timezone')
    @classmethod
    def timezone_name(cls, value):
        return validate_timezone(value) if value is not None else value

    @field_validator('email')
    @classmethod
    def valid_email(cls, value):
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value): raise ValueError('Enter a valid business contact email.')
        return value


@router.put('/business')
def edit_business(payload: BusinessEdit, scope=Depends(context)):
    session,tenant,_=scope
    require(session,'publishing.blueprints.manage')
    from app.db.mongo import get_runtime_mongo_database
    from app.services.blueprint_v2 import BlueprintService, BlueprintVersionConflict
    from app.schemas.blueprint_v2 import BusinessProfile
    service=BlueprintService(get_runtime_mongo_database(get_settings(),database_name=tenant.mongo_db_name))
    current=service.get(str(tenant.id))
    if not current: raise HTTPException(409,'Initialize the canonical business profile before editing it.')
    value=current.business.model_dump(mode='json')
    value.update(name=payload.name,legalName=payload.legalName)
    value['contact']={**value.get('contact',{}),**{key:getattr(payload,key) for key in ('email','phone','addressLine1','addressLine2','city','state','postalCode')},'country':payload.registrationCountry,
        'address':', '.join(filter(None,[payload.addressLine1,payload.addressLine2,payload.city,payload.state,payload.postalCode,payload.registrationCountry]))}
    value['legal']={**value.get('legal',{}),'registrationCountry':payload.registrationCountry,'taxId':payload.taxId}
    try:
        localization = current.localization.model_dump(mode='json')
        localization['country'] = payload.registrationCountry
        if payload.defaultCurrency is not None: localization['defaultCurrency'] = payload.defaultCurrency
        if payload.timezone is not None: localization['timezone'] = payload.timezone
        if payload.dateFormat is not None: localization['dateFormat'] = payload.dateFormat
        updated=service.patch_sections(tenant_id=str(tenant.id),actor_id=str(session.user_id),sections={'business':BusinessProfile.model_validate(value).model_dump(mode='json'), 'localization': localization},expected_version=payload.version)
    except BlueprintVersionConflict as exc: raise HTTPException(409,'Business details changed. Reload before saving.') from exc
    return {'saved':True,'version':updated.metadata.blueprintVersion,'name':updated.business.name}


@router.get('/business/options')
def business_options(scope=Depends(context)):
    require(scope[0], 'publishing.blueprints.read')
    return profile_options()

RESOURCES={
    'media':('media','media.assets.read',('filename','altText','alt'),('filename','url','altText','alt','type','foldername','createdAt')),
    'customers':('customers','commerce.customers.read',('name','first_name','last_name','firstName','lastName','email','phone'),('name','first_name','last_name','firstName','lastName','email','phone','status','created_at','createdAt','addresses')),
    'categories':('commerce_categories','commerce.catalog.read',('name','slug','description'),('name','slug','description','parentId','parent_id','pageStatus','status','attributeSetIds','productTypeKeys')),
    'attributes':('commerce_attribute_sets','commerce.catalog.read',('name','slug','description'),('name','slug','description','attributes','attributeIds','attribute_ids','status')),
    'invoices':('commerce_invoices','commerce.finance.read',('invoice_number','order_number','customer_name','customer_email'),('invoice_number','order_number','order_id','customer_id','customer_name','customer_email','customer_phone','billing_address','shipping_address','items','status','currency','subtotal_minor','discount_minor','tax_minor','shipping_minor','total_minor','subtotal','discount','tax','shipping','total','total_amount','createdAt','issued_at','priceBasis','price_basis','price_list_id')),
}
RESOURCES['invoices'] = (*RESOURCES['invoices'][:3], (*RESOURCES['invoices'][3], 'payment_method', 'paymentMethod', 'payment_mode', 'paymentMode'))

def resource_context(resource,scope):
    if resource not in RESOURCES: raise HTTPException(404,'Business section not found.')
    session,tenant,db=scope
    if not any(value in str(tenant.vertical_packs).lower() for value in ('commerce','ecommerce')): raise HTTPException(403,'Commerce is not configured for this business.')
    collection,permission,search_fields,fields=RESOURCES[resource]
    require(session,permission)
    query={'tenant_id':str(tenant.id)} if resource=='customers' else {}
    if resource=='media': query={'visibility':{'$ne':'private'},'category':{'$nin':['customer','guest']},'guestId':{'$exists':False},'guestProfileId':{'$exists':False},'type':{'$regex':r'^(image/|\.?jpe?g$|\.?png$|\.?webp$|\.?gif$)','$options':'i'}}
    return db[collection],query,search_fields,fields

@router.get('/commerce/summary')
async def summary(response:Response,scope=Depends(context)):
    session,tenant,db=scope
    if not any(value in str(tenant.vertical_packs).lower() for value in ('commerce','ecommerce')): raise HTTPException(403,'Commerce is not configured for this business.')
    items=[]
    for key,collection,permission in [('products','commerce_products','commerce.catalog.read'),('orders','commerce_orders','commerce.orders.read'),('customers','customers','commerce.customers.read'),('invoices','commerce_invoices','commerce.finance.read')]:
        if permission in (session.permissions or []):
            # Customer sessions can read their own orders, not business totals.
            from app.core.authz import is_operator
            if key=='orders' and not is_operator(session): continue
            query={'tenant_id':str(tenant.id)} if key=='customers' else {}
            items.append({'key':key,'total':await db[collection].count_documents(query)})
    response.headers['Cache-Control']='private, no-store'
    return {'items':items}

@router.get('/commerce/analytics')
async def commerce_analytics(response:Response,start:date,end:date,scope=Depends(context)):
    session,tenant,db=scope
    if 'commerce' not in str(tenant.vertical_packs): raise HTTPException(403,'Select a commerce business.')
    require(session,'commerce.orders.read')
    from app.core.authz import is_operator
    if not is_operator(session): raise HTTPException(403,'Business analytics requires an operator role.')
    from app.services.commerce_analytics import report
    response.headers['Cache-Control']='private, no-store'
    return await report(db,start,end,'commerce.finance.read' in (session.permissions or []))


@router.get('/commerce/{resource}')
async def listing(resource:str,response:Response,search:str=Query('',max_length=120),page:int=Query(1,ge=1,le=50000),perPage:int=Query(20,ge=1,le=100),order_id:str|None=Query(None,max_length=120),scope=Depends(context)):
    collection,query,search_fields,fields=resource_context(resource,scope)
    if search.strip(): query['$or']=[{field:{'$regex':re.escape(search.strip()),'$options':'i'}} for field in search_fields]
    if resource=='invoices' and order_id: query['order_id']=order_id
    projection={field:1 for field in fields if field!='addresses'}; projection['id']=1
    total=await collection.count_documents(query)
    rows=await collection.find(query,projection).sort('_id',-1).skip((page-1)*perPage).limit(perPage).to_list(length=perPage)
    response.headers['Cache-Control']='private, no-store'
    return {'items':[public(row) for row in rows],'total':total,'page':page,'perPage':perPage}

@router.get('/commerce/{resource}/{identity}')
async def detail(resource:str,identity:str,response:Response,scope=Depends(context)):
    collection,query,_,fields=resource_context(resource,scope)
    ids=[identity]+([ObjectId(identity)] if ObjectId.is_valid(identity) else [])
    query['$or']=[{'_id':{'$in':ids}},{'id':identity}]
    row=await collection.find_one(query,{field:1 for field in (*fields,'id')})
    if not row: raise HTTPException(404,'Record not found in this business.')
    if resource=='attributes':
        references=row.get('attribute_ids') or row.get('attributeIds') or []
        keys=[str(value) for value in references[:100]]
        keys += [ObjectId(value) for value in keys if ObjectId.is_valid(value)]
        if keys:
            attributes=await scope[2]['commerce_attributes'].find({'_id':{'$in':keys}}, {'name':1,'label':1,'slug':1,'type':1,'values':1,'options':1}).limit(100).to_list(length=100)
            row['resolvedAttributes']=[public(item) for item in attributes]
    response.headers['Cache-Control']='private, no-store'
    return public(row)

# Business-wide branding is available to every vertical under the same scope.
from app.api.routes.mobile_branding import router as mobile_branding_router
router.include_router(mobile_branding_router)
from app.api.routes.mobile_access import router as mobile_access_router
router.include_router(mobile_access_router)
from app.api.routes.mobile_localization import router as mobile_localization_router
router.include_router(mobile_localization_router)
from app.api.routes.mobile_platform_access import router as mobile_platform_access_router
router.include_router(mobile_platform_access_router)
from app.api.routes.mobile_agencies import router as mobile_agencies_router
router.include_router(mobile_agencies_router)
from app.api.routes.mobile_onboarding import router as mobile_onboarding_router
router.include_router(mobile_onboarding_router)
