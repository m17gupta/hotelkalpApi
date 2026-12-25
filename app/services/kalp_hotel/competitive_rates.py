"""Property-private competitive set and manually sourced public-rate observations."""
from datetime import UTC, date, datetime
from typing import Literal
from uuid import uuid4
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)


class Competitor(Strict):
    name:str=Field(min_length=2,max_length=180)
    street_address:str=Field(default='',max_length=400)
    locality:str=Field(default='',max_length=180)
    location:str=Field(default='',max_length=240)
    enabled:bool=True


class Observation(Strict):
    competitor_id:str=Field(min_length=1,max_length=120)
    stay_date:date
    room_class:str=Field(min_length=2,max_length=120)
    mapped_room_type_id:str=Field(min_length=1,max_length=120)
    occupancy:int=Field(ge=1,le=20)
    amount_minor:int=Field(ge=0,le=100_000_000_000)
    currency:str=Field(pattern=r'^[A-Z]{3}$')
    taxes_included:bool|None=None
    inclusions:list[str]=Field(default_factory=list,max_length=30)
    terms:str=Field(default='',max_length=1000)
    source_url:HttpUrl|None=None
    source_label:str=Field(min_length=3,max_length=240)
    rate_basis:Literal['room-night','person-night']='room-night'
    observed_at:datetime

    @model_validator(mode='after')
    def not_future_observation(self):
        now=datetime.now(UTC)
        observed=self.observed_at if self.observed_at.tzinfo else self.observed_at.replace(tzinfo=UTC)
        if observed>now:raise ValueError('Observation time cannot be in the future')
        return self


def db(name):return get_hotel_database(get_settings(),database_name=name)
def public(row):return {key:value for key,value in row.items() if key!='_id'}|{'id':str(row['_id'])}

async def read(name):
    store=db(name)
    competitors=await store['hotel_competitive_set'].find().sort('name',1).limit(101).to_list(length=101)
    observations=await store['hotel_competitive_rate_observations'].find().sort('observedAt',-1).limit(1001).to_list(length=1001)
    if len(competitors)>100 or len(observations)>1000:raise HTTPException(409,'Competitive-rate history exceeds the supported review limit.')
    return {'competitors':[public(row) for row in competitors], 'observations':[public(row) for row in observations],
            'sourceMode':'manual-public-observation','automaticFeed':False,
            'notice':'Comparable rates are private to this business. Missing currency, tax, inclusion or room-class parity is never inferred.'}

def weekly_summary(observations:list[dict],start:date,room_type_id:str,occupancy:int,currency:str,selected_date:date|None=None):
    from datetime import timedelta
    days=[(start+timedelta(days=index)).isoformat() for index in range(7)]
    latest={}
    for row in sorted(observations,key=lambda item:str(item.get('observedAt',''))):
        if row.get('mappedRoomTypeId',row.get('mapped_room_type_id'))!=room_type_id or int(row.get('occupancy',0))!=occupancy or row.get('currency')!=currency or row.get('rateBasis',row.get('rate_basis','room-night'))!='room-night':continue
        day=str(row.get('stayDate',row.get('stay_date','')))
        if day in days:latest[(str(row.get('competitorId',row.get('competitor_id'))),day)]=row
    grouped={}
    for (competitor,day),row in latest.items():grouped.setdefault(competitor,{})[day]=row
    return [{'competitorId':identity,'weekStart':days[0],'weekEnd':days[-1],'coverageDays':len(rows),'averageMinor':round(sum(int(row['amountMinor'] if 'amountMinor' in row else row['amount_minor']) for row in rows.values())/len(rows)),
             'selectedDate':(selected_date or start).isoformat(),'selectedDayMinor':next((int(row['amountMinor'] if 'amountMinor' in row else row['amount_minor']) for day,row in rows.items() if day==(selected_date or start).isoformat()),None),
             'latestObservedAt':max(str(row.get('observedAt','')) for row in rows.values()),'sourceLabels':sorted({str(row.get('sourceLabel',row.get('source_label',''))) for row in rows.values()})}
            for identity,rows in grouped.items()]

async def save_competitor(name,payload,actor,identity=None):
    store=db(name);now=datetime.now(UTC).isoformat();identity=identity or str(uuid4())
    if identity and await store['hotel_competitive_set'].find_one({'_id':identity}):
        await store['hotel_competitive_set'].update_one({'_id':identity},{'$set':payload.model_dump()|{'updatedAt':now,'updatedBy':actor}})
    else:
        await store['hotel_competitive_set'].insert_one({'_id':identity,**payload.model_dump(),'createdAt':now,'createdBy':actor})
    await store['audit_events'].insert_one({'action':'hotel.competitive_set.saved','entityId':identity,'actorUserId':actor,'createdAt':now})
    return public(await store['hotel_competitive_set'].find_one({'_id':identity}))

async def record(name,payload,actor):
    store=db(name)
    if not await store['hotel_competitive_set'].find_one({'_id':payload.competitor_id,'enabled':{'$ne':False}}):raise HTTPException(404,'Enabled competitor not found in this business.')
    identity=str(uuid4());now=datetime.now(UTC).isoformat();doc={'_id':identity,**payload.model_dump(mode='json'),'observedAt':payload.observed_at.isoformat(),'recordedAt':now,'recordedBy':actor}
    await store['hotel_competitive_rate_observations'].insert_one(doc)
    await store['audit_events'].insert_one({'action':'hotel.competitive_rate.recorded','entityId':identity,'competitorId':payload.competitor_id,'actorUserId':actor,'createdAt':now})
    return public(doc)
