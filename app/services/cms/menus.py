"""CMS service functions."""
from typing import Any
from app.repositories import cmsrepo
from app.schemas.cms import (
    PageCreate, ContentTypeCreate, ContentEntryCreate, ContentEntryUpdate,
    ContentTypeUpdate, PageUpdate, HeaderCreate, HeaderUpdate, MenuCreate,
    MenuUpdate, FooterCreate, FooterUpdate, ProposalCreate, BlogCategoryCreate,
    BlogCategoryUpdate, TagCreate, TagUpdate, BlogCreate, BlogUpdate,
)


async def get_menus_list(db_name: str) -> list[dict[str, Any]]:
    return await cmsrepo.get_menus(db_name)


async def create_new_menu(db_name: str, menu: MenuCreate) -> dict[str, Any] | None:
    return await cmsrepo.create_menu(db_name, menu)


async def bulk_import_menu(db_name: str, menu: Any) -> list[dict[str, Any]] | None:
    return await cmsrepo.import_menu(db_name, menu)


async def delete_cms_menu(db_name: str, menu_key: str) -> bool:
    return await cmsrepo.delete_menu(db_name, menu_key)


async def update_cms_menu(db_name: str, menu_key: str, menu: MenuUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_menu(db_name, menu_key, menu)
