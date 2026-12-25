from sqlalchemy.orm import Session
from app.repositories.commerce import collections as repo


async def list_collections(db: Session, *, tenant_slug: str, db_name: str) -> list[dict]:
    return await repo.list_collections(db, tenant_slug=tenant_slug, db_name=db_name)


async def create_collection(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await repo.create_collection(db, tenant_slug=tenant_slug, db_name=db_name, **data)
