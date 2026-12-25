"""Property-scoped, compare-and-set aggregates for small Hotel catalogs."""
from datetime import UTC, datetime
from hashlib import sha256
import json
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database, property_identity


def database(name):
    return get_hotel_database(get_settings(), database_name=name)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, default=str, separators=(',', ':')).encode()).hexdigest()


def identity(name, kind):
    return digest([property_identity(name), kind])


async def read(name, kind):
    table=database(name)['hotel_catalogs']
    current=await table.find_one({'_id':identity(name,kind)})
    if current:return current
    old=await table.find({'kind':kind}).limit(1001).to_list(length=1001)
    if len(old)>1000:raise HTTPException(409,'Historical Hotel catalogs require reconciliation.')
    if len(old)==1:return old[0]  # Preserve its ID/revision; provenance does not scope it.
    items={}
    for record in old:
        for item in record.get('items',[]):
            key=item.get('id') or item.get('key') or digest(item)
            if key in items and items[key]!=item:
                raise HTTPException(409,'Historical catalog items conflict. Reconcile them before editing this catalog.')
            items[key]=item
    return {'_id':identity(name,kind),'kind':kind,'revision':0,'items':list(items.values())}


async def save(name, kind, previous, items, actor, action):
    table = database(name)['hotel_catalogs']
    if len(previous.get('changes', [])) >= 10000:
        raise HTTPException(409, 'Catalog audit retention requires administrator reconciliation before another edit.')
    stamp = {'actorId': actor, 'action': action, 'at': datetime.now(UTC), 'revision': previous['revision'] + 1}
    values = {'kind': kind, 'items': items, 'revision': stamp['revision'], 'lastChange': stamp}
    # Evidence lives in the same atomic document as the change. No best-effort audit.
    try:
        if previous['revision'] == 0:
            await table.insert_one({'_id': previous['_id'], **values, 'changes': [stamp]})
        else:
            result = await table.update_one({'_id': previous['_id'], 'revision': previous['revision']},
                                           {'$set': values, '$push': {'changes': stamp}})
            if result.matched_count != 1: raise HTTPException(409, 'Catalog changed. Reload before saving.')
    except DuplicateKeyError:
        raise HTTPException(409, 'Catalog changed. Reload before saving.') from None
    return previous | values
