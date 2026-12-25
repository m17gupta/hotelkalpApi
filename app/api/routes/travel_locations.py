"""Business-owned Travel locations; regions, cities and destinations share one master."""
from datetime import UTC, datetime
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from app.core.authz import require_permission
from app.core.security import SessionContext
from app.core.travel_access import require_travel_business
from app.core.config import get_settings
from app.db import mongo
from app.repositories.travel import _find_one_by_id, _update_by_id

router = APIRouter(dependencies=[Depends(require_travel_business)])
COLLECTION = 'travel_locations'

class LocationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=180)
    location_type: Literal['country', 'state', 'region', 'city', 'destination', 'place']
    country_code: str = Field(default='', pattern=r'^([A-Z]{2})?$')
    parent_id: str | None = Field(default=None, max_length=120)
    description: str = Field(default='', max_length=5000)
    enabled: bool = True

def serialize(row):
    return {'id': str(row.get('_id') or row.get('id')), **{key:row.get(key,field.default) for key,field in LocationRequest.model_fields.items()}, 'package_usage_count':row.get('package_usage_count',0), 'day_usage_count':row.get('day_usage_count',0)}

async def validate_parent(db_name, payload, identity=None):
    parent = payload.parent_id
    seen = {identity} if identity else set()
    for _ in range(100):
        if not parent: return
        if parent in seen: raise HTTPException(409, 'Location hierarchy cannot contain a cycle.')
        seen.add(parent)
        row = await _find_one_by_id(db_name, COLLECTION, parent)
        if row is None: raise HTTPException(422, 'Parent location must belong to this business.')
        parent = row.get('parent_id')
    raise HTTPException(422, 'Location hierarchy is too deep.')

@router.get('/locations')
async def list_locations(session: SessionContext = Depends(require_permission('travel.packages.read'))):
    database=mongo.get_runtime_motor_database(get_settings(),database_name=session.tenant_db_name)
    rows=await database[COLLECTION].find().to_list(length=1000)
    return {'items':[serialize(row) for row in rows]}

@router.post('/locations',status_code=201)
async def create_location(payload: LocationRequest,session: SessionContext = Depends(require_permission('travel.packages.manage'))):
    await validate_parent(session.tenant_db_name,payload)
    database=mongo.get_runtime_motor_database(get_settings(),database_name=session.tenant_db_name)
    row={**payload.model_dump(),'createdAt':datetime.now(UTC),'updatedAt':datetime.now(UTC)}
    result=await database[COLLECTION].insert_one(row)
    return {**payload.model_dump(),'id':str(result.inserted_id)}

@router.put('/locations/{identity}')
async def update_location(identity: str,payload: LocationRequest,session: SessionContext = Depends(require_permission('travel.packages.manage'))):
    if not await _find_one_by_id(session.tenant_db_name,COLLECTION,identity): raise HTTPException(404,'Location not found in this business.')
    await validate_parent(session.tenant_db_name,payload,identity)
    row=await _update_by_id(session.tenant_db_name,COLLECTION,document_id=identity,data=payload.model_dump())
    return serialize(row)


class DayTypeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=80)
    enabled: bool = True


def day_type_result(row):
    return {'id':str(row['_id']), 'name':row['name'], 'enabled':row.get('enabled',True)}


@router.get('/day-types')
async def list_day_types(session: SessionContext = Depends(require_permission('travel.packages.read'))):
    database=mongo.get_runtime_motor_database(get_settings(),database_name=session.tenant_db_name)
    rows=await database['travel_day_types'].find().to_list(length=1000)
    return {'items':[day_type_result(row) for row in rows]}


@router.post('/day-types',status_code=201)
async def create_day_type(payload: DayTypeRequest,session: SessionContext = Depends(require_permission('travel.packages.manage'))):
    from hashlib import sha256
    database=mongo.get_runtime_motor_database(get_settings(),database_name=session.tenant_db_name)
    identity='day-'+sha256(' '.join(payload.name.split()).casefold().encode()).hexdigest()[:20]
    await database['travel_day_types'].update_one({'_id':identity},{'$setOnInsert':{**payload.model_dump(),'createdAt':datetime.now(UTC)}},upsert=True)
    return day_type_result(await database['travel_day_types'].find_one({'_id':identity}))


@router.put('/day-types/{identity}')
async def update_day_type(identity: str,payload: DayTypeRequest,session: SessionContext = Depends(require_permission('travel.packages.manage'))):
    database=mongo.get_runtime_motor_database(get_settings(),database_name=session.tenant_db_name)
    result=await database['travel_day_types'].update_one({'_id':identity},{'$set':{**payload.model_dump(),'updatedAt':datetime.now(UTC)}})
    if not result.matched_count: raise HTTPException(404,'Day type not found in this business.')
    return day_type_result(await database['travel_day_types'].find_one({'_id':identity}))
