from sqlalchemy.orm import Session
from app.repositories.commerce import brands as repo


async def list_brands(db: Session, *, tenant_slug: str, db_name: str) -> list[dict]:
    items = await repo.list_brands(db, tenant_slug=tenant_slug, db_name=db_name)
    return items


async def get_brand_detail(db: Session, *, db_name: str, brand_id: str) -> dict | None:
    return await repo.get_brand_detail(db, db_name=db_name, brand_id=brand_id)


async def create_brand(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await repo.create_brand(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def update_brand(db: Session, *, db_name: str, tenant_slug: str, brand_id: str, **data) -> dict | None:
    return await repo.update_brand(db, db_name=db_name, tenant_slug=tenant_slug, brand_id=brand_id, **data)


async def delete_brand(db: Session, *, db_name: str, tenant_slug: str, brand_id: str) -> bool:
    return await repo.delete_brand(db, db_name=db_name, tenant_slug=tenant_slug, brand_id=brand_id)
