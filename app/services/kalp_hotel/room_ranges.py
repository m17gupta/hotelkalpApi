"""Fixed-range metadata upserts. Preview, atomic receipt, and stable identities."""
from datetime import UTC, datetime
import re
from bson import ObjectId
from fastapi import HTTPException
from app.models.kalp_hotel.rooms import KalpHotelRoom
from app.repositories.kalp_hotel import catalog_state as store, rooms, room_types
from app.repositories.kalp_hotel.compatibility import identity_filter, map_identity, storage_fields
from app.schemas.kalp_hotel.rooms import CreateRoomRequest
from app.services.kalp_hotel import floors
from app.services.kalp_hotel.room_attributes import validate_room
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.transaction_support import require_transactions


def numbers(start, count):
    match = re.fullmatch(r'(.*?)([0-9]+)', start)
    if not match: raise HTTPException(422, 'Start must end with a room number.')
    prefix, digits = match.groups()
    if int(digits) + count - 1 > 999999999: raise HTTPException(422, 'Room range is too large.')
    return [prefix + str(int(digits) + offset).zfill(len(digits)) for offset in range(count)]


async def plan(name, payload):
    db = store.database(name)
    inventory = await rooms.list_all(name)
    targets = payload.numbers if payload.numbers is not None else numbers(payload.start, payload.count)
    patch = payload.metadata.model_dump(exclude_unset=True)
    await floors.resolve(name, patch)
    kind=None
    if patch.get('room_type_id'):
        kind = await room_types.get_by_id(name, patch['room_type_id'])
        if not kind or kind.is_test or kind.sample_data: raise HTTPException(422, 'Select an operational room type.')
        patch['room_type_name'] = kind.name
        from app.services.kalp_hotel.room_type_options import require_name
        await require_name(name,kind.name)
    actions = []
    for number in targets:
        matches = [row for row in inventory if str(row.room_number).strip().casefold() == number.casefold()]
        if len(matches) > 1: raise HTTPException(409, 'Duplicate room numbers require reconciliation before this range can be saved.')
        old = matches[0] if matches else None
        if old and payload.create_only: raise HTTPException(409,f'Room {number} is already added. Refresh the room list.')
        if old and (old.is_test or old.sample_data): raise HTTPException(409, 'This range includes sample inventory. Reconcile it explicitly first.')
        if not old and not patch.get('room_type_id'): raise HTTPException(422, 'Choose a room type to create the missing rooms.')
        values = patch if old else CreateRoomRequest(room_number=number, **patch).model_dump()
        await validate_room(name, values, old, inventory=inventory, known_type=kind, name_validated=kind is not None)
        raw = await db['rooms'].find_one(await identity_filter(db['rooms'], old.id)) if old else None
        actions.append({'number': number, 'action': 'update' if old else 'create', 'id': old.id if old else None,
                        'before': raw, 'values': storage_fields(KalpHotelRoom, values)})
    public = [{'number': row['number'], 'action': row['action'], 'id': row['id']} for row in actions]
    result = {'contractVersion': 'hotel.inventory.v1', 'items': public, 'createCount': sum(row['action'] == 'create' for row in actions),
              'updateCount': sum(row['action'] == 'update' for row in actions), 'metadata': patch}
    result['previewHash'] = store.digest([store.identity(name, 'range'), actions])
    return result, actions


def receipt_id(name, actor, key):
    return store.identity(name, 'room-range:' + actor + ':' + key)


async def status(name, actor, key):
    row = await store.database(name)['hotel_command_receipts'].find_one({'_id': receipt_id(name, actor, key)})
    return row['result'] if row else {'status': 'not_received', 'confirmedCount': 0}


async def save(name, payload, actor):
    db = store.database(name)
    key = receipt_id(name, actor, payload.request_key)
    serialized=payload.model_dump(mode='json')
    if payload.numbers is None: serialized.pop('numbers')
    if not payload.create_only: serialized.pop('create_only')
    signature = store.digest(serialized)
    async with inventory_lock(name):
        old = await db['hotel_command_receipts'].find_one({'_id': key})
        if old:
            if old['signature'] != signature: raise HTTPException(409, 'Request key already belongs to another range or preview.')
            return old['result']
        await require_transactions(db)
        preview, actions = await plan(name, payload)
        if preview['previewHash'] != payload.preview_hash: raise HTTPException(409, 'Inventory changed. Review a fresh range preview before saving.')
        now = datetime.now(UTC)
        try:
            async with await db.client.start_session() as transaction:
                async with transaction.start_transaction():
                    output = []
                    for action in actions:
                        raw = action['before']
                        if raw:
                            current = await db['rooms'].find_one({'_id': raw['_id']}, session=transaction)
                            if current != raw: raise HTTPException(409, 'Room metadata changed. Review the range again.')
                            await db['rooms'].update_one({'_id': raw['_id']}, {'$set': action['values'] | {'updatedAt': now}}, session=transaction)
                            doc = raw | action['values'] | {'updatedAt': now}
                        else:
                            doc = {'_id': ObjectId(), **action['values'], 'createdAt': now, 'updatedAt': now}
                            await db['rooms'].insert_one(doc, session=transaction)
                        output.append({'number': action['number'], 'action': action['action'], 'id': map_identity(doc)['id']})
                    result = preview | {'status': 'complete', 'confirmedCount': len(output), 'items': output}
                    await db['hotel_command_receipts'].insert_one({'_id': key, 'kind': 'room-range', 'signature': signature,
                        'result': result, 'actorId': actor, 'createdAt': now}, session=transaction)
                    await db['audit_events'].insert_one({'action': 'hotel.rooms.range-saved', 'actorId': actor, 'receiptId': key,
                        'roomIds': [row['id'] for row in output], 'at': now}, session=transaction)
        except HTTPException: raise
        except Exception as error:
            raise HTTPException(503, 'Range save outcome is uncertain. Read its request status and retry the identical request key and payload.') from error
        return result
