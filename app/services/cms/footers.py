"""CMS service functions."""
from typing import Any
from app.repositories import cmsrepo
from app.schemas.cms import (
    PageCreate, ContentTypeCreate, ContentEntryCreate, ContentEntryUpdate,
    ContentTypeUpdate, PageUpdate, HeaderCreate, HeaderUpdate, MenuCreate,
    MenuUpdate, FooterCreate, FooterUpdate, ProposalCreate, BlogCategoryCreate,
    BlogCategoryUpdate, TagCreate, TagUpdate, BlogCreate, BlogUpdate,
)


async def get_footers_list(db_name: str) -> list[dict[str, Any]]:
    return await cmsrepo.get_footers(db_name)


async def create_new_footer(db_name: str, footer: FooterCreate) -> dict[str, Any] | None:
    return await cmsrepo.create_footer(db_name, footer)


async def delete_cms_footer(db_name: str, footer_id: str) -> bool:
    return await cmsrepo.delete_footer(db_name, footer_id)


async def update_cms_footer(db_name: str, footer_id: str, footer: FooterUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_footer(db_name, footer_id, footer)
