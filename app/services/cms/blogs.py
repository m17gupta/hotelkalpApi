"""CMS service functions."""
from typing import Any
from app.repositories import cmsrepo
from app.schemas.cms import BlogCreate, BlogUpdate


async def get_blogs_list(db_name: str) -> list[dict[str, Any]]:
    return await cmsrepo.get_blogs(db_name)


async def get_blog_by_id(db_name: str, blog_id: str) -> dict[str, Any] | None:
    return await cmsrepo.get_blog_by_id(db_name, blog_id)


async def create_new_blog(db_name: str, blog: BlogCreate) -> dict[str, Any] | None:
    return await cmsrepo.create_blog(db_name, blog)


async def update_blog(db_name: str, blog_id: str, blog: BlogUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_blog(db_name, blog_id, blog)


async def delete_blog(db_name: str, blog_id: str) -> bool:
    return await cmsrepo.delete_blog(db_name, blog_id)
