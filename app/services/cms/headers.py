"""CMS service functions."""
from typing import Any
from app.repositories import cmsrepo
from app.schemas.cms import (
    PageCreate, ContentTypeCreate, ContentEntryCreate, ContentEntryUpdate,
    ContentTypeUpdate, PageUpdate, HeaderCreate, HeaderUpdate, MenuCreate,
    MenuUpdate, FooterCreate, FooterUpdate, ProposalCreate, BlogCategoryCreate,
    BlogCategoryUpdate, TagCreate, TagUpdate, BlogCreate, BlogUpdate,
)


async def get_headers_list(db_name: str) -> list[dict[str, Any]]:
    return await cmsrepo.get_headers(db_name)


async def create_new_header(db_name: str, header: HeaderCreate) -> dict[str, Any] | None:
    return await cmsrepo.create_header(db_name, header)


async def delete_cms_header(db_name: str, header_id: str) -> bool:
    return await cmsrepo.delete_header(db_name, header_id)


async def update_cms_header(db_name: str, header_id: str, header: HeaderUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_header(db_name, header_id, header)


async def get_header_by_id(db_name: str, header_id: str) -> dict[str, Any] | None:
    return await cmsrepo.get_header_by_id(db_name, header_id)
