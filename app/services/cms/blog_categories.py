"""CMS service functions."""
from typing import Any
from app.repositories import cmsrepo
from app.schemas.cms import BlogCategoryCreate, BlogCategoryUpdate


async def get_blog_categories_list(db_name: str) -> list[dict[str, Any]]:
    return await cmsrepo.get_blog_categories(db_name)


async def create_new_blog_category(db_name: str, category: BlogCategoryCreate) -> dict[str, Any] | None:
    return await cmsrepo.create_blog_category(db_name, category)


async def update_blog_category(db_name: str, category_id: str, category: BlogCategoryUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_blog_category(db_name, category_id, category)


async def delete_blog_category(db_name: str, category_id: str) -> bool:
    return await cmsrepo.delete_blog_category(db_name, category_id)
