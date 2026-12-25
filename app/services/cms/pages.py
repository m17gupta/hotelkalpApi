"""CMS service functions."""
from typing import Any
from app.core.redis import redis_client
from app.repositories import cmsrepo
from app.schemas.cms import (
    PageCreate, ContentTypeCreate, ContentEntryCreate, ContentEntryUpdate,
    ContentTypeUpdate, PageUpdate, HeaderCreate, HeaderUpdate, MenuCreate,
    MenuUpdate, FooterCreate, FooterUpdate, ProposalCreate, BlogCategoryCreate,
    BlogCategoryUpdate, TagCreate, TagUpdate, BlogCreate, BlogUpdate,
)


def _invalidate_pages_cache(db_name: str):
    keys = redis_client.keys(f"pages:{db_name}:*")
    if keys:
        redis_client.delete(*keys)


async def get_pages_list(db_name: str, slug: str | None = None) -> list[dict[str, Any]] | dict[str, Any] | None:
    return await cmsrepo.get_pages(db_name, slug)


async def create_new_page(db_name: str, page: PageCreate) -> dict[str, Any] | None:
    return await cmsrepo.create_page(db_name, page)


async def delete_cms_page(db_name: str, page_id: str) -> bool:
    return await cmsrepo.delete_page(db_name, page_id)


async def update_cms_page(db_name: str, page_id: str, page: PageUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_page(db_name, page_id, page)


async def update_page_by_slug(db_name: str, slug: str, page: PageUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_page_by_slug(db_name, slug, page)


async def get_page_by_id(db_name: str, page_id: str) -> dict[str, Any] | None:
    return await cmsrepo.get_page_by_id(db_name, page_id)
