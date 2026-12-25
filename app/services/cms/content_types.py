"""CMS service functions."""
from typing import Any
from app.repositories import cmsrepo
from app.schemas.cms import ContentTypeCreate, ContentTypeUpdate


async def create_new_content_type(db_name: str, content_type: ContentTypeCreate) -> dict[str, Any] | None:
    return await cmsrepo.create_content_type(db_name, content_type)


async def get_content_types_list(db_name: str) -> list[dict[str, Any]]:
    return await cmsrepo.get_content_types(db_name)


async def get_content_type_by_slug(db_name: str, slug: str) -> dict[str, Any] | None:
    return await cmsrepo.get_content_type_by_slug(db_name, slug)


async def update_content_type(db_name: str, content_type_id: str, content_type: ContentTypeUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_content_type(db_name, content_type_id, content_type)


async def delete_content_type(db_name: str, content_type_id: str) -> bool:
    return await cmsrepo.delete_content_type(db_name, content_type_id)
