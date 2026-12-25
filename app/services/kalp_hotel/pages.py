from app.repositories.kalp_hotel import pages as repo


async def list_all(
    db_name: str,
    slug: str | None = None,
    published: bool | None = None,
) -> list[dict]:
    items = await repo.list_all(db_name, slug=slug, published=published)
    return [item.model_dump(by_alias=True) for item in items]


async def get_by_id(db_name: str, id: str) -> dict | None:
    item = await repo.get_by_id(db_name, id)
    return item.model_dump(by_alias=True) if item else None


async def create(db_name: str, data: dict) -> dict:
    item = await repo.create(db_name, data)
    return item.model_dump(by_alias=True)


async def update_by_slug(db_name: str, slug: str, data: dict) -> dict:
    item = await repo.update_by_slug(db_name, slug, data)
    return item.model_dump(by_alias=True)


async def update_by_id(db_name: str, id: str, data: dict) -> dict | None:
    item = await repo.update_by_id(db_name, id, data)
    return item.model_dump(by_alias=True) if item else None


async def delete(db_name: str, id: str) -> bool:
    return await repo.delete(db_name, id)
