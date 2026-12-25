from typing import Any
from app.repositories import kalp_setting_repo
from app.schemas.requests import VerticalCreate, VerticalUpdate

async def get_verticals_list(db_name: str) -> list[dict[str, Any]]:
    return await kalp_setting_repo.get_verticals(db_name)

async def get_vertical_detail(db_name: str, vertical_id: str) -> dict[str, Any] | None:
    return await kalp_setting_repo.get_vertical_by_id(db_name, vertical_id)

async def create_new_vertical(db_name: str, vertical: VerticalCreate) -> dict[str, Any]:
    return await kalp_setting_repo.create_vertical(db_name, vertical)

async def update_vertical_setting(db_name: str, vertical_id: str, vertical: VerticalUpdate) -> dict[str, Any] | None:
    return await kalp_setting_repo.update_vertical(db_name, vertical_id, vertical)

async def delete_vertical_setting(db_name: str, vertical_id: str) -> bool:
    return await kalp_setting_repo.delete_vertical(db_name, vertical_id)
