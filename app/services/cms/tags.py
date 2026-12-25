"""CMS service functions."""
from typing import Any
from app.repositories import cmsrepo
from app.schemas.cms import TagCreate, TagUpdate


async def get_tags_list(db_name: str) -> list[dict[str, Any]]:
    return await cmsrepo.get_tags(db_name)


async def create_new_tag(db_name: str, tag: TagCreate) -> dict[str, Any] | None:
    return await cmsrepo.create_tag(db_name, tag)


async def update_tag(db_name: str, tag_id: str, tag: TagUpdate) -> dict[str, Any] | None:
    return await cmsrepo.update_tag(db_name, tag_id, tag)


async def delete_tag(db_name: str, tag_id: str) -> bool:
    return await cmsrepo.delete_tag(db_name, tag_id)
