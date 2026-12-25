from app.services.kalp_hotel.inventory_lock import serialized_inventory
from app.repositories.kalp_hotel import pricing as repo


async def list_all(db_name: str) -> list[dict]:
    items = await repo.list_all(db_name)
    return [item.model_dump(by_alias=True) for item in items]


async def get_by_id(db_name: str, id: str) -> dict | None:
    item = await repo.get_by_id(db_name, id)
    return item.model_dump(by_alias=True) if item else None


@serialized_inventory
async def create(db_name: str, data: dict) -> dict:
    item = await repo.create(db_name, data)
    return item.model_dump(by_alias=True)


@serialized_inventory
async def update(db_name: str, id: str, data: dict) -> dict | None:
    item = await repo.update(db_name, id, data)
    return item.model_dump(by_alias=True) if item else None


@serialized_inventory
async def delete(db_name: str, id: str) -> bool:
    return await repo.delete(db_name, id)


@serialized_inventory
async def upsert_by_room_id(db_name: str, room_id: str, data: dict) -> dict:
    existing = await repo.get_by_room_id(db_name, room_id)
    if existing:
        item = await repo.update(db_name, existing.id, data)
    else:
        data["room_id"] = room_id
        item = await repo.create(db_name, data)
    return item.model_dump(by_alias=True)
