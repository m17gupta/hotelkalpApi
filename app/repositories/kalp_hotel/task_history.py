"""One-document revision compare-and-swap keeps a task and its history together."""
from datetime import datetime, UTC
from hashlib import sha256
import json
from fastapi import HTTPException

LIMIT=200


def revision_filter(expected):
    return {'$or':[{'revision':0},{'revision':{'$exists':False}}]} if expected==0 else {'revision':expected}


def event(before,data,revision,actor):
    if not actor:
        raise HTTPException(401,'A signed-in task actor is required.')
    changes={}
    for key,value in data.items():
        if key in {'_id','updatedAt','createdAt','revision','taskHistory'} or before.get(key)==value:
            continue
        # Record text changes without duplicating private notes in every event.
        digest=lambda item:sha256(json.dumps(item,sort_keys=True,default=str,separators=(',',':')).encode()).hexdigest()
        changes[key]={'beforeHash':digest(before.get(key)),'afterHash':digest(value)}
        if key in {'status','priority','assignedUserId'}:
            changes[key]={'before':before.get(key),'after':value}
    return {'revision':revision,'actorId':str(actor),'at':datetime.now(UTC).isoformat(),'changes':changes}


def tracked_create(doc,tracked,actor):
    if tracked:
        doc['revision']=1
        doc['taskHistory']=[{**event({},doc,1,actor),'action':'created'}]
    return doc


async def update_task(collection,identity,data,expected,actor):
    before=await collection.find_one(identity)
    if not before:
        return None
    actual=before.get('revision',0)
    if (actual and expected is None) or (expected is not None and expected!=actual):
        raise HTTPException(409,'Task changed. Reload its current revision before saving.')
    query={'$and':[identity,revision_filter(actual)]}
    update={'$set':data}
    if expected is not None:
        history=before.get('taskHistory',[])
        if len(history)>=LIMIT:
            raise HTTPException(409,'Task history is full. Preserve this record and create a follow-up task.')
        record=event(before,data,actual+1,actor)
        if not record['changes'] and actual>0:
            return before
        record['action']='tracking_started' if actual==0 else 'updated'
        update['$set']={**data,'revision':actual+1}
        update['$push']={'taskHistory':record}
    result=await collection.update_one(query,update)
    if result.matched_count!=1:
        raise HTTPException(409,'Task changed. Reload its current revision before saving.')
    return await collection.find_one(identity)


async def delete_untracked(collection,identity,many=False):
    # Preserve tracked history, including when a legacy delete races an upgrade.
    if await collection.find_one({'$and':[identity,{'revision':{'$gt':0}}]}):
        raise HTTPException(409,'Tracked tasks retain their history. Update task status instead of deleting.')
    query={'$and':[identity,revision_filter(0)]}
    result=await (collection.delete_many(query) if many else collection.delete_one(query))
    return result.deleted_count>0
