"""Minimal housekeeping projection: no guest, billing, notes or staff contacts."""
from datetime import UTC, datetime
from fastapi import HTTPException
from app.db.hotel_scope import property_identity
from app.repositories.kalp_hotel.compatibility import identity_filter
from app.services.kalp_hotel.mobile_operations import database, page, search_query, fingerprint, OPERATIONAL


def room_view(row):
    value = {'id':str(row.get('_id',row.get('id'))), 'room':str(row.get('roomNumber',row.get('room_number',''))),
             'status':row.get('status','available'), 'readiness':row.get('readiness','Unconfirmed')}
    return value | {'sourceHash':fingerprint([value,str(row.get('updatedAt',row.get('updated_at','')))])}


async def rooms(name, search, offset, limit):
    result = await page(database(name)['rooms'], {**OPERATIONAL,'isActive':{'$ne':False}, **search_query(search,('roomNumber','room_number'))}, offset, limit)
    result['items'] = [room_view(row) for row in result['items']]
    return result


async def update(name, identity, source_hash, readiness, actor):
    collection = database(name)['rooms']
    query = await identity_filter(collection,identity)
    row = await collection.find_one({**query,**OPERATIONAL,'isActive':{'$ne':False}})
    if not row: raise HTTPException(404,'Room not found in this business.')
    if room_view(row)['sourceHash'] != source_hash: raise HTTPException(409,'Room status changed. Refresh before saving.')
    now = datetime.now(UTC)
    # Compare all fields used by the review hash; generic inventory edits also
    # update updatedAt, so concurrent changes cannot be overwritten silently.
    expected = {key:row[key] if key in row else {'$exists':False} for key in ('updatedAt','updated_at','readiness','status')}
    result = await collection.update_one({**query,**expected},{'$set':{'readiness':readiness,'updatedAt':now},
        '$push':{'readinessHistory':{'$each':[{'at':now,'by':actor,'from':row.get('readiness','Unconfirmed'),'to':readiness}],'$slice':-100}}})
    if result.matched_count != 1: raise HTTPException(409,'Room status changed. Refresh before saving.')
    return room_view(await collection.find_one(query))


def task_filter(actor):
    return {**OPERATIONAL,'notificationsSuppressed':{'$ne':True},'$or':[{'assignedUserId':actor},{'assigned_user_id':actor},
        {'$and':[{'assignedUserId':{'$in':[None,'']}},{'assigned_user_id':{'$in':[None,'']}}]}]}


def event_key(row):
    return fingerprint([str(row.get('_id',row.get('id'))),row.get('revision',0),str(row.get('updatedAt',row.get('updated_at','')))])


async def notifications(name, actor, offset, limit):
    db=database(name)
    result=await page(db['housekeeping'],task_filter(actor),offset,limit)
    keys=[event_key(row) for row in result['items']]
    reads=await db['hotel_housekeeping_notification_reads'].find({'actor':actor,'eventKey':{'$in':keys}}).limit(limit).to_list(length=limit)
    seen={row['eventKey'] for row in reads}
    result['items']=[{'id':event_key(row),'taskId':row['id'],'room':str(row.get('roomNumber',row.get('room_number',''))),
        'status':row.get('status','pending'),'at':row.get('updatedAt',row.get('createdAt')),'read':event_key(row) in seen} for row in result['items']]
    return result


async def mark_read(name, actor, task_id, key):
    db=database(name)
    row=await db['housekeeping'].find_one({'$and':[await identity_filter(db['housekeeping'],task_id),task_filter(actor)]})
    if not row or event_key(row)!=key: raise HTTPException(409,'This notification changed. Refresh notifications.')
    identity=fingerprint([property_identity(name),actor,key])
    await db['hotel_housekeeping_notification_reads'].update_one({'_id':identity},{'$setOnInsert':{'actor':actor,'eventKey':key,'readAt':datetime.now(UTC)}},upsert=True)
    return {'read':True}
