from sqlalchemy.orm import Session

from app.repositories.commerce import warehouses as repo


async def list_warehouses(
    db: Session, *, tenant_slug: str, db_name: str
) -> list[dict]:
    return await repo.list_warehouses(db, tenant_slug=tenant_slug, db_name=db_name)


async def create_warehouse(
    db: Session, *, tenant_slug: str, db_name: str, **data
) -> dict:
    return await repo.create_warehouse(
        db, tenant_slug=tenant_slug, db_name=db_name, **data
    )
