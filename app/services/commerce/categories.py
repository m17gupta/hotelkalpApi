from typing import Any
from sqlalchemy.orm import Session
from app.repositories.commerce import categories as repo
from app.services.errors import ConflictError


def _serialize_category(model: dict) -> dict:
    created_at = model.get("createdAt")
    updated_at = model.get("updatedAt")
    return {
        "id": str(model.get("id", "")),
        "name": model.get("name", ""),
        "slug": model.get("slug", ""),
        "type": model.get("type"),
        "parentId": str(model.get("parentId")) if model.get("parentId") else None,
        "description": model.get("description", ""),
        "pageStatus": model.get("pageStatus", "published"),
        "bannerImageUrl": model.get("bannerImageUrl", ""),
        "metaTitle": model.get("metaTitle", ""),
        "metaDescription": model.get("metaDescription", ""),
        "title": model.get("title", ""),
        "createdAt": created_at.isoformat() if hasattr(created_at, "isoformat") else created_at,
        "updatedAt": updated_at.isoformat() if hasattr(updated_at, "isoformat") else updated_at,
    }


async def list_categories(db: Session, *, tenant_slug: str, db_name: str) -> dict[str, Any]:
    items = await repo.list_categories(db, tenant_slug=tenant_slug, db_name=db_name)
    serialized = [_serialize_category(item) for item in items]
    return {
        "categories": serialized,
        "total": len(serialized),
    }


async def get_category_detail(db: Session, *, db_name: str, category_id: str) -> dict | None:
    item = await repo.get_category_detail(db, db_name=db_name, category_id=category_id)
    if not item:
        return None
    return _serialize_category(item)


async def get_category_by_slug(db: Session, *, db_name: str, slug: str) -> dict | None:
    item = await repo.get_category_by_slug(db, db_name=db_name, slug=slug)
    if not item:
        return None
    return _serialize_category(item)


async def create_category(db: Session, *, tenant_slug: str, **data) -> dict:
    try:
        db_name = data.pop("db_name", None)
        return await repo.create_category(db, tenant_slug=tenant_slug, db_name=db_name, **data)
    except Exception:
        raise ConflictError("Category slug already exists")


async def update_category(db: Session, *, db_name: str, tenant_slug: str, category_id: str, **data) -> dict | None:
    item = await repo.update_category(db, db_name=db_name, tenant_slug=tenant_slug, category_id=category_id, **data)
    if item:
        return _serialize_category(item)
    return None


async def delete_category(db: Session, *, db_name: str, tenant_slug: str, category_id: str) -> bool:
    return await repo.delete_category(db, db_name=db_name, tenant_slug=tenant_slug, category_id=category_id)


async def delete_all_categories(db: Session, *, db_name: str, tenant_slug: str) -> int:
    return await repo.delete_all_categories(db, db_name=db_name, tenant_slug=tenant_slug)
