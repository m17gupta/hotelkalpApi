from app.repositories.kalp_hotel import nearby_places as repo
from app.db.hotel_scope import get_hotel_database, property_identity
from app.core.config import get_settings
from fastapi import HTTPException
from app.services.kalp_hotel.business_compatibility import singleton_record
from pymongo.errors import DuplicateKeyError


def order_collection(db_name):
    return get_hotel_database(get_settings(), database_name=db_name)['hotel_nearby_order']


async def snapshot(db_name):
    items = [item.model_dump(by_alias=True) for item in await repo.list_all(db_name)]
    order = await singleton_record(order_collection(db_name), property_identity(db_name)) or {}
    positions = {value: index for index, value in enumerate(order.get('ids', []))}
    items.sort(key=lambda item: positions.get(item['id'], len(positions)))
    return {'items': items, 'orderRevision': order.get('revision', 0), 'capabilities': {'manualFields': True, 'reorder': True}}


async def reorder(db_name, ids, expected_revision):
    current = await snapshot(db_name)
    if len(ids) != len(set(ids)) or set(ids) != {item['id'] for item in current['items']}:
        raise HTTPException(409, 'Nearby places changed. Reload the list before saving its order.')
    table = order_collection(db_name)
    previous = await singleton_record(table, property_identity(db_name))
    key = previous['_id'] if previous else property_identity(db_name)
    if current['orderRevision'] != expected_revision:
        raise HTTPException(409, 'The order changed. Reload before saving.')
    record = {'ids': ids, 'revision': expected_revision + 1}
    try:
        if expected_revision == 0:
            await table.insert_one({'_id': key, **record})
        else:
            result = await table.update_one({'_id': key, 'revision': expected_revision}, {'$set': record})
            if not result.matched_count:
                raise HTTPException(409, 'The order changed. Reload before saving.')
    except DuplicateKeyError:
        raise HTTPException(409, 'The order changed. Reload before saving.') from None
    return await snapshot(db_name)


async def list_all(db_name: str) -> list[dict]:
    return (await snapshot(db_name))['items']


async def get_by_id(db_name: str, id: str) -> dict | None:
    item = await repo.get_by_id(db_name, id)
    return item.model_dump(by_alias=True) if item else None


async def create(db_name: str, data: dict) -> dict:
    item = await repo.create(db_name, data)
    return item.model_dump(by_alias=True)


async def update(db_name: str, id: str, data: dict) -> dict | None:
    item = await repo.update(db_name, id, data)
    return item.model_dump(by_alias=True) if item else None


async def delete(db_name: str, id: str) -> bool:
    return await repo.delete(db_name, id)
