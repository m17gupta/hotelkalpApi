"""Canonical customer profiles: tenant scope, stable addresses and safe revisions."""
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
import json
import re
from bson import ObjectId
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.services.business_profile import COUNTRIES

EDIT_FIELDS = ('name','first_name','last_name','firstName','lastName','email','contactEmail','phone','addresses','gstin','metadata','status','updated_at','updatedAt','customerEditVersion')
ADDRESS_FIELDS = ('id','label','firstName','lastName','phone','street','addressLine2','city','state','zipCode','country','isDefault','isDefaultBilling','isDefaultShipping')

def digest(value):
    def stable(item):
        if isinstance(item,datetime):
            return (item.replace(tzinfo=UTC) if item.tzinfo is None else item.astimezone(UTC)).isoformat(timespec='milliseconds')
        return str(item)
    return sha256(json.dumps(value,sort_keys=True,default=stable,separators=(',',':')).encode()).hexdigest()

def identity_query(tenant_id, identity):
    ids=[identity]+([ObjectId(identity)] if ObjectId.is_valid(identity) else [])
    return {'tenant_id':str(tenant_id),'_id':{'$in':ids}}

def addresses(row):
    result=[]
    for index, original in enumerate(row.get('addresses') or []):
        item=deepcopy(original)
        item['id']=str(item.get('id') or f'legacy-{index}-{digest(original)[:16]}')
        # Keep a legacy single default meaningful until separate defaults are saved.
        item.setdefault('isDefaultBilling',bool(item.get('isDefault')))
        item.setdefault('isDefaultShipping',bool(item.get('isDefault')))
        result.append(item)
    return result

def customer_type(row):
    return ((row.get('metadata') or {}).get('commerce') or {}).get('customerType','regular')

def revision(row):
    return digest({key:row.get(key) for key in EDIT_FIELDS})

def public_customer(row, detail=True):
    value={key:row.get(key) for key in ('name','first_name','last_name','firstName','lastName','email','phone','status','created_at','createdAt') if key in row}
    value.update(id=str(row['_id']),customerType=customer_type(row))
    value['email']=row.get('contactEmail',row.get('email',''))
    if detail:
        value.update(version=revision(row),orderEmail=row.get('email',''),gstin=row.get('gstin') or '',addresses=[{key:item[key] for key in ADDRESS_FIELDS if key in item} for item in addresses(row)])
    return value

async def customer_or_404(db, tenant_id, identity):
    row=await db['customers'].find_one(identity_query(tenant_id,identity))
    if not row: raise HTTPException(404,'Customer not found in this business.')
    return row

def changes(payload, current, wholesale_enabled):
    values=payload.model_dump(exclude={'version'})
    email=values['email'].strip().lower()
    if not current or email!=str(current.get('contactEmail',current.get('email')) or '').strip().lower():
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email): raise HTTPException(422,'Enter a valid customer email.')
    gstin=values['gstin'].strip().upper()
    if gstin and gstin!=str((current or {}).get('gstin') or '').upper() and not re.fullmatch(r'[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]',gstin):
        raise HTTPException(422,'Enter a 15-character customer GSTIN. This checks format, not registration status.')
    if values['customerType']=='wholesale' and customer_type(current or {})!='wholesale' and not wholesale_enabled:
        raise HTTPException(403,'Wholesale is not active in this business package.')
    old_addresses={item['id']:item for item in addresses(current or {})}
    seen=set(); defaults={'isDefaultBilling':0,'isDefaultShipping':0}; merged=[]
    for item in values['addresses']:
        key=item['id']
        if key in seen: raise HTTPException(422,'Each address needs its own identity.')
        seen.add(key)
        old=old_addresses.get(key,{})
        if item['country'] and item['country'] not in COUNTRIES and item['country']!=old.get('country'):
            raise HTTPException(422,'Choose a supported address country.')
        for purpose in defaults: defaults[purpose]+=int(item[purpose])
        # Preserve unknown historical address fields while applying explicit edits.
        merged.append({**old,**item,'isDefault':item['isDefaultShipping']})
    if any(count>1 for count in defaults.values()): raise HTTPException(422,'Choose at most one default address for each purpose.')
    metadata=deepcopy((current or {}).get('metadata') or {})
    metadata['commerce']={**metadata.get('commerce',{}),'customerType':values['customerType']}
    return {'name':values['name'],('contactEmail' if current else 'email'):email,'phone':values['phone'],'gstin':gstin,'addresses':merged,'metadata':metadata}

async def save_customer(db, tenant_id, actor_id, payload, wholesale_enabled, identity=None, key=None):
    collection=db['customers']; current=await customer_or_404(db,tenant_id,identity) if identity else None
    request_hash=digest(payload.model_dump())
    new_id=ObjectId(sha256(f'{tenant_id}:{actor_id}:{key}'.encode()).hexdigest()[:24]) if key else ObjectId()
    if not current:
        prior=await collection.find_one({'_id':new_id,'tenant_id':str(tenant_id)})
        if prior:
            if prior.get('customerCreateReceipt',{}).get('hash')!=request_hash: raise HTTPException(409,'This save key belongs to a different customer draft.')
            return prior
    receipt=(current or {}).get('lastCustomerEdit') or {}
    if current and key and receipt.get('key')==key and receipt.get('actorId')==str(actor_id):
        if receipt.get('hash')!=request_hash: raise HTTPException(409,'This save key belongs to a different customer edit.')
        return current
    if current and payload.version!=revision(current): raise HTTPException(409,'Customer changed. Reload and review before saving.')
    value=changes(payload,current,wholesale_enabled)
    if not current:
        duplicate=await collection.find_one({'tenant_id':str(tenant_id),'email':value['email'],'_id':{'$ne':new_id}})
        if duplicate: raise HTTPException(409,'A customer with this email already exists in this business.')
    now=datetime.now(UTC)
    value.update(updated_at=now,customerEditVersion=int((current or {}).get('customerEditVersion') or 0)+1,
        lastCustomerEdit={'actorId':str(actor_id),'at':now,'action':'updated' if current else 'created','key':key,'hash':request_hash})
    try:
        if current:
            query={'_id':current['_id'],'tenant_id':str(tenant_id)}
            for field in ('updated_at','updatedAt','customerEditVersion'):
                query[field]=current[field] if field in current else {'$exists':False}
            result=await collection.update_one(query,{'$set':value})
            if result.matched_count!=1: raise HTTPException(409,'Customer changed. Reload and review before saving.')
            return {**current,**value}
        # Match the canonical unique email/tenant contract; never invent a login email.
        try:
            await collection.create_index([('tenant_id',1),('email',1)],unique=True,
                name='commerce_customer_email_'+sha256(str(tenant_id).encode()).hexdigest()[:16],partialFilterExpression={'tenant_id':str(tenant_id)})
        except DuplicateKeyError:
            raise HTTPException(409,'Existing customers in this business contain duplicate login emails. Resolve those duplicates before adding another customer.') from None
        from app.services.auth import hash_password
        from secrets import token_urlsafe
        from starlette.concurrency import run_in_threadpool
        row={**value,'_id':new_id,'tenant_id':str(tenant_id),'role':'customer','status':'active','wishlist':[],
            'created_at':now,'hashed_password':await run_in_threadpool(hash_password,token_urlsafe(32)),
            'customerCreateReceipt':{'actorId':str(actor_id),'hash':request_hash,'at':now}}
        await collection.insert_one(row)
        return row
    except DuplicateKeyError:
        prior=await collection.find_one({'_id':new_id,'tenant_id':str(tenant_id)}) if not current else None
        if prior and prior.get('customerCreateReceipt',{}).get('hash')==request_hash: return prior
        raise HTTPException(409,'A customer with this email already exists in this business.') from None
