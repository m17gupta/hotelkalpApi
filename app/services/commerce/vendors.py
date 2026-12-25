from sqlalchemy.orm import Session
from app.repositories.commerce import vendors as repo


async def list_vendors(db: Session, *, tenant_slug: str, db_name: str) -> list[dict]:
    return await repo.list_vendors(db, tenant_slug=tenant_slug, db_name=db_name)


async def create_vendor(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await repo.create_vendor(db, tenant_slug=tenant_slug, db_name=db_name, **data)
