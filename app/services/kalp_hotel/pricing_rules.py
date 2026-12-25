"""Canonical pricing-rule CRUD shared by Admin and Mobile, with revision safety."""
from datetime import datetime, UTC
from hashlib import sha256
from fastapi import HTTPException
from app.repositories.kalp_hotel import pricing_rules as repo, room_types
from app.repositories.kalp_hotel.compatibility import identity_filter, map_identity, storage_fields
from app.models.kalp_hotel.pricing_rules import KalpHotelPricingRule
from app.schemas.kalp_hotel.pricing_rules import CreatePricingRuleRequest
from app.services.kalp_hotel.inventory_lock import serialized_inventory
from app.services.kalp_hotel.rate_calendar import application_mode
from app.services.kalp_hotel.planning_calendar import database

def view(item):
    result=item.model_dump(by_alias=True)
    result['applicationMode']=application_mode(result)
    return result

async def list_all(db_name):
    return [view(item) for item in await repo.list_all(db_name) if not item.is_test and not item.sample_data]

async def get_by_id(db_name, id):
    item=await repo.get_by_id(db_name,id)
    return view(item) if item else None

async def validate(db_name,data,previous=None):
    candidate=(previous.model_dump() if previous else {})|data
    fields=CreatePricingRuleRequest.model_fields
    try: CreatePricingRuleRequest.model_validate({k:v for k,v in candidate.items() if k in fields})
    except ValueError as error: raise HTTPException(422,'Review the pricing rule dates, weekdays and amount.') from error
    identity=candidate.get('room_type_id')
    if not previous or identity!=previous.room_type_id or candidate.get('application_mode')=='automatic':
        kind=await room_types.get_by_id(db_name,identity)
        if not kind or kind.is_test or kind.sample_data: raise HTTPException(422,'Select an operational room type in this business.')

@serialized_inventory
async def create(db_name,data):
    values=dict(data); key=values.pop('request_key',None)
    await validate(db_name,values)
    values['revision']=1
    if not key: return view(await repo.create(db_name,values))
    identity='rule-'+sha256(key.encode()).hexdigest()
    table=database(db_name)['pricing_rules']; stored=storage_fields(KalpHotelPricingRule,values)
    existing=await table.find_one({'_id':identity})
    if existing:
        if any(existing.get(k)!=v for k,v in stored.items()): raise HTTPException(409,'This request key belongs to a different rule. Reload before editing.')
        return view(KalpHotelPricingRule(**map_identity(existing)))
    now=datetime.now(UTC)
    await table.insert_one({'_id':identity,**stored,'createdAt':now,'updatedAt':now})
    return await get_by_id(db_name,identity)

@serialized_inventory
async def update(db_name,id,data):
    values=dict(data); expected=values.pop('expected_revision',None)
    item=await repo.get_by_id(db_name,id)
    if not item:return None
    await validate(db_name,values,item)
    table=database(db_name)['pricing_rules']; query=await identity_filter(table,id)
    stored=storage_fields(KalpHotelPricingRule,values)
    if expected is not None:
        if item.revision==expected+1 and all(item.model_dump(by_alias=True).get(k)==v for k,v in stored.items()): return view(item)
        if item.revision!=expected: raise HTTPException(409,'This rule changed. Reload before saving.')
        query={'$and':[query,{'$or':[{'revision':0},{'revision':{'$exists':False}}]} if expected==0 else {'revision':expected}]}
    result=await table.update_one(query,{'$set':stored|{'updatedAt':datetime.now(UTC)},'$inc':{'revision':1}})
    if not result.matched_count: raise HTTPException(409,'This rule changed. Reload before saving.')
    return await get_by_id(db_name,id)

@serialized_inventory
async def delete(db_name,id,expected_revision=None):
    table=database(db_name)['pricing_rules']; item=await repo.get_by_id(db_name,id)
    if not item:return expected_revision is not None
    query=await identity_filter(table,id)
    if expected_revision is not None:
        if item.revision!=expected_revision: raise HTTPException(409,'This rule changed. Reload before deleting.')
        query={'$and':[query,{'$or':[{'revision':0},{'revision':{'$exists':False}}]} if expected_revision==0 else {'revision':expected_revision}]}
    result=await table.delete_one(query)
    if not result.deleted_count:raise HTTPException(409,'This rule changed. Reload before deleting.')
    return True
