from sqlalchemy.orm import Session
from app.repositories.commerce import attribute_sets as repo


async def list_attribute_sets(db: Session, *, tenant_slug: str, db_name: str) -> list[dict]:
    return await repo.list_attribute_sets(db, tenant_slug=tenant_slug, db_name=db_name)

async def get_attribute_authoring_context(*, db_name: str) -> dict:
    return await repo.attribute_authoring_context(db_name=db_name)


async def create_attribute_set(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await repo.create_attribute_set(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def update_attribute_set(db: Session, *, db_name: str, tenant_slug: str, **data) -> dict | None:
    return await repo.update_attribute_set(db, db_name=db_name, tenant_slug=tenant_slug, **data)


async def delete_attribute_set(db: Session, *, db_name: str, tenant_slug: str, **data) -> bool:
    return await repo.delete_attribute_set(db, db_name=db_name, tenant_slug=tenant_slug, **data)


async def bulk_import_attribute_sets(*, db_name: str, payload: list[dict]) -> list[dict]:
    return await repo.bulk_import_attribute_sets(db_name=db_name, payload=payload)
