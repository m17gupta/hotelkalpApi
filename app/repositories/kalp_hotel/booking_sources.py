"""Business-owned source catalog. Archiving never rewrites booking history."""
from uuid import uuid5, NAMESPACE_URL
from pymongo.errors import DuplicateKeyError
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.services.kalp_hotel import ota_catalog

def collection(db_name):
    return get_runtime_motor_database(get_settings(), database_name=db_name)['hotel_booking_sources']

# Direct sources are available without enabling an OTA. Explicit saved settings
# override these defaults; historical source records and booking labels survive.
DIRECT_SOURCES = (
    {'_id':'builtin:ta','name':'TA','category':'agent','active':True},
    {'_id':'builtin:social','name':'Facebook / Instagram','category':'campaign','active':True},
    {'_id':'builtin:other','name':'Other','category':'other','active':True},
)

def direct_key(name):
    name=ota_catalog.normalized(name)
    if name in {'ta','travelagent','travelagency'}: return 'builtin:ta'
    if name in {'facebook','instagram','facebookinstagram','instagramfacebook','fbinstagram'}: return 'builtin:social'
    if name=='other': return 'builtin:other'
    return None

def public(doc):
    item=ota_catalog.provider(doc.get('otaProvider'),doc['name']) if ota_catalog.normalized(doc.get('category')) in {'ota','onlinetravelagency'} else None
    category=doc.get('category','')
    if not item and direct_key(doc['name'])=='builtin:ta': category='agent'
    return {'id': str(doc['_id']), 'name': doc['name'], 'active': doc.get('active', True), 'category':category, 'categorySupported':True,
            'otaProvider':item['id'] if item else None,'apiConnected':False}

async def list_all(db_name):
    docs=await collection(db_name).find().sort('name', 1).to_list(length=1000)
    represented={direct_key(doc['name']) for doc in docs if doc.get('category')!='ota'}
    return [public(doc) for doc in docs]+[public(doc) for doc in DIRECT_SOURCES if doc['_id'] not in represented]

async def save(db_name, name, active, id=None, category=None, ota_provider=None):
    name = name.strip()
    if not name:
        raise HTTPException(422, 'Enter a booking source name.')
    coll = collection(db_name)
    existing=await coll.find_one({'_id':id}) if id else None
    builtin=next((row for row in DIRECT_SOURCES if row['_id']==id),None)
    if builtin and not existing:
        # Saving a checkbox persists this business's choice, including inactive.
        if name != builtin['name'] or category not in (None,builtin['category']):
            raise HTTPException(422,'Keep the standard source name and category.')
        await coll.update_one({'_id':id},{'$setOnInsert':{k:v for k,v in builtin.items() if k not in {'_id','active'}},'$set':{'active':active}},upsert=True)
        return public(await coll.find_one({'_id':id}))
    effective_category=category if category is not None else (existing or {}).get('category','')
    key=ota_catalog.validate(name,effective_category,ota_provider or (existing or {}).get('otaProvider') if ota_catalog.normalized(effective_category) in {'ota','onlinetravelagency'} else None,active)
    changed_identity = not existing or ota_catalog.normalized(existing['name'])!=ota_catalog.normalized(name)
    if changed_identity:
        for row in await coll.find().to_list(length=1000):
            if str(row['_id'])==id:continue
            old=public(row)
            if (key and old.get('otaProvider')==key) or ota_catalog.normalized(row['name'])==ota_catalog.normalized(name):
                raise HTTPException(409,'This source already exists. Use its checkbox to activate or deactivate it.')
    if id:
        result = await coll.update_one({'_id': id}, {'$set': {'name': name, 'active': active, 'otaProvider':key, **({'category':category.strip()} if category is not None else {})}})
        if not result.matched_count:
            raise HTTPException(404, 'Booking source not found.')
    else:
        id = str(uuid5(NAMESPACE_URL,'kalp:booking-source:'+db_name+':'+(key or ota_catalog.normalized(name))))
        try:
            await coll.insert_one({'_id': id, 'name': name, 'active': active, 'category':(category or '').strip(),'otaProvider':key})
        except DuplicateKeyError:
            raise HTTPException(409,'This source already exists. Refresh its saved availability.') from None
    return public(await coll.find_one({'_id': id}))

async def validate_selection(db_name, data, existing=None):
    if 'booking_source_id' not in data:
        return data  # Legacy integrations and historical values remain compatible.
    id = data.get('booking_source_id')
    if existing and id == existing.get('booking_source_id'):
        data['booking_source'] = existing.get('booking_source')
        return data  # Keep the historical label on unrelated edits, including archived sources.
    if not id:
        return data
    doc = next((row for row in await list_all(db_name) if row['id']==id and row['active']),None)
    if not doc:
        raise HTTPException(422, 'Select an active booking source for this business.')
    ota_catalog.validate(doc['name'],doc.get('category'),doc.get('otaProvider'),True)
    data['booking_source'] = doc['name']
    return data
