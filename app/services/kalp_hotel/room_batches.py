"""Idempotent room creation on replica sets and standalone Mongo deployments.

Standalone writes use a durable command receipt. An interrupted insert can expose
some rooms; retry resumes the exact IDs instead of creating another batch. This
does not change the transactional requirements of bookings or financial writes.
The caller holds the property's inventory lock throughout.
"""
from datetime import UTC, datetime
from bson import ObjectId
from fastapi import HTTPException
from pymongo.errors import PyMongoError
from app.models.kalp_hotel.room_types import KalpHotelRoomType
from app.repositories.kalp_hotel.compatibility import map_identity
from app.schemas.kalp_hotel.room_attributes import validate_attributes


async def validate_missing(db, documents):
    """Recheck current inventory/type rules after an interrupted command."""
    numbers = {str(row.get('roomNumber', row.get('room_number', ''))).strip() for row in documents}
    candidates = list(numbers) + [int(number) for number in numbers if number.isdigit()]
    occupied = await db['rooms'].find({'$or': [{'roomNumber': {'$in': candidates}}, {'room_number': {'$in': candidates}}]}).limit(101).to_list(length=101)
    if any(str(row.get('roomNumber', row.get('room_number', ''))).strip() in numbers for row in occupied):
        raise HTTPException(409, 'A room number in this unfinished batch was saved by another operation. Review the rooms already saved before closing or replacing this batch.')
    types = {}
    for document in documents:
        identity = str(document.get('roomTypeId', document.get('room_type_id', '')))
        if identity not in types:
            choices = [{'_id': identity}, {'id': identity}]
            if ObjectId.is_valid(identity): choices.append({'_id': ObjectId(identity)})
            matches = await db['room_types'].find({'$or': choices}).limit(2).to_list(length=2)
            if len(matches) != 1: raise HTTPException(409, 'The room type for this unfinished batch is missing or ambiguous. Review the saved rooms and room type before continuing.')
            types[identity] = KalpHotelRoomType(**map_identity(matches[0]))
        try: validate_attributes(types[identity].attributes, document.get('attributeOverrides', document.get('attribute_overrides', {})))
        except ValueError as error: raise HTTPException(409, 'The room type changed while this batch was unfinished. Review its room attributes before continuing.') from error


async def batch_state(db, receipt):
    ids = [ObjectId(value) for value in receipt['ids']]
    rows = await db['rooms'].find({'_id': {'$in': ids}}).to_list(length=len(ids))
    by_id = {str(row['_id']): row for row in rows}
    return {'status': 'complete' if len(rows) == len(ids) else 'pending',
            'confirmedCount': len(rows), 'expectedCount': len(ids),
            'rows': [by_id[value] for value in receipt['ids'] if value in by_id]}


async def resume_batch(db, receipt):
    state = await batch_state(db, receipt)
    if state['status'] != 'complete':
        if not receipt.get('documents'):
            raise HTTPException(409, 'A previously saved room was removed. Review the inventory before creating another batch.')
        existing_ids = {str(row['_id']) for row in state['rows']}
        missing = [row for row in receipt['documents'] if str(row['_id']) not in existing_ids]
        await validate_missing(db, missing)
        # Ordered insertion plus stable IDs makes partial completion observable
        # and replayable; already acknowledged rooms are never overwritten.
        try:
            await db['rooms'].insert_many(missing, ordered=True)
        except PyMongoError as error:
            raise HTTPException(503, 'Room save is awaiting confirmation. Keep this batch and retry to resume it without duplicates.') from error
        state = await batch_state(db, receipt)
    if state['status'] != 'complete':
        raise HTTPException(503, 'Some rooms are still awaiting confirmation. Retry the same batch.')
    await db['hotel_command_receipts'].update_one({'_id': receipt['_id']}, {'$set': {'status': 'complete', 'completedAt': datetime.now(UTC)}, '$unset': {'documents': ''}})
    return state['rows']


async def persist_batch(db, key, signature, documents):
    receipt = {'_id': key, 'signature': signature, 'ids': [str(row['_id']) for row in documents], 'status': 'complete', 'createdAt': datetime.now(UTC)}
    topology = await db.client.admin.command('hello')
    if topology.get('setName') or topology.get('msg') == 'isdbgrid':
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                await db['rooms'].insert_many(documents, session=transaction)
                await db['hotel_command_receipts'].insert_one(receipt, session=transaction)
        return documents
    receipt.update(status='pending', documents=documents)
    await db['hotel_command_receipts'].insert_one(receipt)
    return await resume_batch(db, receipt)
