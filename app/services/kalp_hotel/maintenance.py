from app.repositories.kalp_hotel import maintenance as repo


async def list_all(db_name: str) -> list[dict]:
    items = await repo.list_all(db_name)
    return [item.model_dump(by_alias=True) for item in items]


async def get_by_id(db_name: str, id: str) -> dict | None:
    item = await repo.get_by_id(db_name, id)
    return item.model_dump(by_alias=True) if item else None


async def create(db_name: str, data: dict, *, actor_id=None) -> dict:
    item = await repo.create(db_name, data, tracked=data.pop('track_changes',False), actor_id=actor_id)
    return item.model_dump(by_alias=True)


async def update(db_name: str, id: str, data: dict, *, actor_id=None) -> dict | None:
    item = await repo.update(db_name, id, data, expected_revision=data.pop('expected_revision',None), actor_id=actor_id)
    return item.model_dump(by_alias=True) if item else None


async def delete(db_name: str, id: str) -> bool:
    return await repo.delete(db_name, id)
