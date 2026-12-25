"""CMS service functions."""
from typing import Any
from app.repositories import cmsrepo
from app.schemas.cms import ContentEntryCreate, ContentEntryUpdate


async def create_new_content_entry(db_name: str, slug: str, entry: ContentEntryCreate) -> dict[str, Any] | None:
    return await cmsrepo.create_content_entry(db_name, slug, entry)


async def get_content_entries_list(db_name: str, slug: str, limit: int | None = None) -> list[dict[str, Any]]:
    return await cmsrepo.get_content_entries(db_name, slug, limit=limit)


async def get_content_entry_by_id(db_name: str, slug: str, entry_id: str) -> dict[str, Any] | None:
    return await cmsrepo.get_content_entry_by_id(db_name, slug, entry_id)


async def update_content_entry(db_name: str, slug: str, entry_id: str, entry: ContentEntryUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_content_entry(db_name, slug, entry_id, entry)


async def delete_content_entry(db_name: str, slug: str, entry_id: str) -> bool:
    return await cmsrepo.delete_content_entry(db_name, slug, entry_id)
