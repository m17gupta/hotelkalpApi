from sqlalchemy.orm import Session
from app.repositories.commerce import manufacturers as repo


def _serialize_manufacturer(model: dict) -> dict:
    return {
        "id": str(model.get("id", "")),
        "name": model.get("name", ""),
        "slug": model.get("slug", ""),
        "code": model.get("code"),
        "description": model.get("description"),
        "status": model.get("status"),
        "createdAt": model.get("createdAt"),
        "updatedAt": model.get("updatedAt"),
    }


async def list_manufacturers(db: Session, *, tenant_slug: str, db_name: str) -> list[dict]:
    items = await repo.list_manufacturers(db, tenant_slug=tenant_slug, db_name=db_name)
    return [_serialize_manufacturer(item) for item in items]


async def get_manufacturer_detail(db: Session, *, db_name: str, manufacturer_id: str) -> dict | None:
    item = await repo.get_manufacturer_detail(db, db_name=db_name, manufacturer_id=manufacturer_id)
    return _serialize_manufacturer(item) if item else None


async def create_manufacturer(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await repo.create_manufacturer(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def update_manufacturer(db: Session, *, db_name: str, tenant_slug: str, manufacturer_id: str, **data) -> dict | None:
    item = await repo.update_manufacturer(db, db_name=db_name, tenant_slug=tenant_slug, manufacturer_id=manufacturer_id, **data)
    return _serialize_manufacturer(item) if item else None


async def delete_manufacturer(db: Session, *, db_name: str, tenant_slug: str, manufacturer_id: str) -> bool:
    return await repo.delete_manufacturer(db, db_name=db_name, tenant_slug=tenant_slug, manufacturer_id=manufacturer_id)
