from sqlalchemy.orm import Session
from app.repositories.commerce import products as repo


async def list_products(db: Session, *, tenant_slug: str, db_name: str, **filters) -> dict:
    return await repo.list_products(db, tenant_slug=tenant_slug, db_name=db_name, **filters)


async def list_variants_for_products(
    db: Session, *, tenant_slug: str, db_name: str, product_ids: list[str]
) -> list[dict]:
    return await repo.list_variants_for_products(
        db, tenant_slug=tenant_slug, db_name=db_name, product_ids=product_ids
    )


async def get_product_detail(*, db_name: str, product_id: str) -> dict | None:
    return await repo.get_product_detail(db_name=db_name, product_id=product_id)


async def get_product_by_slug(db: Session, *, db_name: str, slug: str) -> dict | None:
    return await repo.get_product_by_slug(db, db_name=db_name, slug=slug)


async def create_product(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict:
    return await repo.create_product(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def update_product(db: Session, *, tenant_slug: str, db_name: str, **data) -> dict | None:
    return await repo.update_product(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def delete_product(db: Session, *, tenant_slug: str, db_name: str, **data) -> bool:
    return await repo.delete_product(db, tenant_slug=tenant_slug, db_name=db_name, **data)


async def delete_all_products(db: Session, *, db_name: str, tenant_slug: str) -> int:
    return await repo.delete_all_products(db, db_name=db_name, tenant_slug=tenant_slug)
