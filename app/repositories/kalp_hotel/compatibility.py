"""Preserve website identities and field spelling at the legacy storage boundary."""
from bson import ObjectId
from fastapi import HTTPException

def map_identity(doc: dict) -> dict:
    result=dict(doc)
    storage_id=result.pop('_id')
    result['id']=str(result.get('id') or storage_id)
    return result

async def identity_filter(collection, value: str) -> dict:
    choices=[{'id':value}]
    try: choices.append({'_id':ObjectId(value)})
    except Exception: choices.append({'_id':value})
    matches=await collection.find({'$or':choices},{'_id':1}).limit(2).to_list(length=2)
    if len(matches)>1: raise HTTPException(409,'Hotel record identity is ambiguous; reconcile it before editing.')
    return {'_id':matches[0]['_id']} if matches else {'_id':{'$in':[]}}

def storage_fields(model, data: dict) -> dict:
    result={}
    for key,value in data.items():
        if key == "room_name" and "name" in model.model_fields and model.model_fields["name"].alias == "roomName": key = "name"
        field=model.model_fields.get(key)
        target=(field.alias or key) if field else key
        if target in result and result[target]!=value:
            raise ValueError('Conflicting hotel field aliases.')
        result[target]=value
    return result

async def collection_name(database, domain: str, default: str) -> str:
    """Only accept reviewed physical aliases; never arbitrary collection names."""
    choices={'maintenance':{'maintenance','kalp_hotel_maintenance'}, 'nearby':{'nearby','nearby_places'}}
    config=await database['hotel_workspace_config'].find_one({'_id':'hotel-workspace-v1'})
    selected=(config or {}).get('collectionMap',{}).get(domain,default)
    if selected not in choices.get(domain,{default}):
        raise HTTPException(409,'Hotel collection mapping is invalid.')
    return selected
