from app.repositories.kalp_hotel import gallery as repo
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from bson import ObjectId
from fastapi import HTTPException

async def resolve_asset(db_name,data):
    asset_id=data.get('media_asset_id')
    if not asset_id:return data
    if not ObjectId.is_valid(asset_id):raise HTTPException(422,'Select a public-safe media asset.')
    db=get_runtime_motor_database(get_settings(),database_name=db_name)
    asset=await db['media'].find_one({'_id':ObjectId(asset_id),'visibility':{'$ne':'private'},'category':{'$ne':'customer'}})
    if not asset or not asset.get('url'):raise HTTPException(422,'The gallery asset is unavailable or private.')
    return data|{'url':asset['url']}


async def list_all(db_name: str) -> list[dict]:
    items = await repo.list_all(db_name)
    return [item.model_dump(by_alias=True) for item in items]


async def get_by_id(db_name: str, id: str) -> dict | None:
    item = await repo.get_by_id(db_name, id)
    return item.model_dump(by_alias=True) if item else None


async def create(db_name: str, data: dict) -> dict:
    data=await resolve_asset(db_name,data)
    item = await repo.create(db_name, data)
    return item.model_dump(by_alias=True)


async def update(db_name: str, id: str, data: dict) -> dict | None:
    data=await resolve_asset(db_name,data)
    item = await repo.update(db_name, id, data)
    return item.model_dump(by_alias=True) if item else None


async def delete(db_name: str, id: str) -> bool:
    return await repo.delete(db_name, id)
