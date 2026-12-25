"""Index Travel image references in the existing tenant Media collection."""
from datetime import UTC, datetime
import hashlib
from urllib.parse import urlsplit
from bson import ObjectId
from app.core.config import get_settings
from app.db import mongo
from app.services.errors import ConflictError

IMAGE_KEYS={'images','coverImage','coverImages','customImages','image'}

def image_references(value,path=''):
    if isinstance(value,dict):
        for key,item in value.items():
            child=f'{path}.{key}' if path else key
            if key in IMAGE_KEYS:
                for index,url in enumerate(item if isinstance(item,list) else [item]):
                    if isinstance(url,str) and url:
                        parsed=urlsplit(url)
                        if parsed.scheme in {'http','https'} and parsed.netloc and not parsed.username:
                            yield url,f'{child}.{index}'
            elif isinstance(item,(dict,list)):
                yield from image_references(item,child)
    elif isinstance(value,list):
        for index,item in enumerate(value):
            yield from image_references(item,f'{path}.{index}')

async def index_record_media(database_name,collection,record_id,record,*,validate_only=False):
    db=mongo.get_runtime_motor_database(get_settings(),database_name=database_name)
    refs=list(image_references(record))
    existing={}
    for url,_ in refs:
        asset=await db['media'].find_one({'url':url})
        if asset and (asset.get('visibility')=='private' or asset.get('category')=='customer'):
            raise ConflictError('Private customer media cannot be attached to Travel content.')
        existing[url]=asset
    if validate_only:
        return []
    # Remove only this record's old references; the shared asset is retained.
    await db['media'].update_many({'travelReferences.record_id':str(record_id),'travelReferences.collection':collection},{'$pull':{'travelReferences':{'record_id':str(record_id),'collection':collection}}})
    assets=set()
    for url,path in refs:
        prior=existing[url]
        identity=prior['_id'] if prior else ObjectId(hashlib.sha256(url.encode()).hexdigest()[:24])
        await db['media'].update_one({'_id':identity},{'$setOnInsert':{'url':url,'filename':urlsplit(url).path.rsplit('/',1)[-1] or 'Travel image','type':'image','visibility':'public','category':'travel','foldername':'Travel','providerKind':'external-reference','createdAt':datetime.now(UTC)},'$set':{'updatedAt':datetime.now(UTC)},'$addToSet':{'travelReferences':{'collection':collection,'record_id':str(record_id),'path':path}}},upsert=True)
        assets.add(str(identity))
    return sorted(assets)
