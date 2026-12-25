from app.services.kalp_hotel.inventory_lock import serialized_inventory
from app.repositories.kalp_hotel import room_types
from app.services.kalp_hotel.room_attributes import effective_room, validate_room
from app.repositories.kalp_hotel import rooms as repo
from app.services.kalp_hotel.reservation_status import room_rows
from fastapi import HTTPException

async def has_history(db_name,room):
    from app.services.kalp_hotel.planning_calendar import database
    db=database(db_name); number=str(room.room_number)
    numbers=[number]+([int(number)] if number.isdigit() else [])
    query={'$or':[{'roomId':str(room.id)},{'room_id':str(room.id)}, {'roomNumber':{'$in':numbers}}, {'room_number':{'$in':numbers}}, {'room':{'$in':numbers}}]}
    for collection in ('bookings','hotel_service_orders','housekeeping','maintenance','pricing','hotel_room_blocks'):
        if await db[collection].find_one(query,{'_id':1}): return True
    # Old immutable invoice snapshots can retain the legacy room column.
    if await db['hotel_invoices'].find_one({'$or':[{'snapshot.invoice.items.room':{'$in':numbers}},{'data.invoice.items.room':{'$in':numbers}}]},{'_id':1}): return True
    return False

@serialized_inventory
async def retire(db_name,identity):
    room=await repo.get_by_id(db_name,identity)
    if not room: return {'id':identity,'outcome':'deleted'}
    if await has_history(db_name,room):
        await repo.update(db_name,identity,{'is_active':False})
        return {'id':identity,'outcome':'inactive','number':str(room.room_number)}
    await repo.delete(db_name,identity)
    return {'id':identity,'outcome':'deleted','number':str(room.room_number)}


async def list_all(db_name: str, room_type_id: str | None = None) -> list[dict]:
    items = await repo.list_all(db_name, room_type_id=room_type_id)
    types = {item.id: item for item in await room_types.list_all(db_name)}
    return await room_rows(db_name, [effective_room(item, types.get(item.room_type_id)) for item in items])


async def get_by_id(db_name: str, id: str) -> dict | None:
    item = await repo.get_by_id(db_name, id)
    return (await room_rows(db_name, [effective_room(item, await room_types.get_by_id(db_name, item.room_type_id))]))[0] if item else None


@serialized_inventory
async def create(db_name: str, data: dict, *, actor_id: str | None = None) -> dict:
    await validate_room(db_name, data)
    from app.services.kalp_hotel.floors import resolve
    await resolve(db_name, data, enroll=True, actor=actor_id)
    item = await repo.create(db_name, data)
    return effective_room(item, await room_types.get_by_id(db_name, item.room_type_id))


@serialized_inventory
async def update(db_name: str, id: str, data: dict, *, actor_id: str | None = None) -> dict | None:
    existing = await repo.get_by_id(db_name, id)
    if not existing: return None
    await validate_room(db_name, data, existing)
    from app.services.kalp_hotel.floors import resolve
    await resolve(db_name, data, existing, enroll=True, actor=actor_id)
    item = await repo.update(db_name, id, data)
    return effective_room(item, await room_types.get_by_id(db_name, item.room_type_id)) if item else None


@serialized_inventory
async def delete(db_name: str, id: str) -> bool:
    room=await repo.get_by_id(db_name,id)
    if room and await has_history(db_name,room): raise HTTPException(409,'This room has history. Make it inactive instead.')
    return await repo.delete(db_name, id)


@serialized_inventory
async def delete_by_floor(db_name: str, floor: str) -> int:
    for room in await repo.list_all(db_name):
        if room.floor==floor and await has_history(db_name,room): raise HTTPException(409,'This floor has room history. Make its rooms inactive instead.')
    return await repo.delete_by_floor(db_name, floor)
