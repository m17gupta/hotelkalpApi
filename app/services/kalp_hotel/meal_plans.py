from fastapi import HTTPException
from app.services.kalp_hotel.inventory_lock import serialized_inventory
from app.repositories.kalp_hotel import meal_plans as repo


async def list_all(db_name: str) -> list[dict]:
    items = await repo.list_all(db_name)
    return [item.model_dump(by_alias=True) for item in items]


async def get_by_id(db_name: str, id: str) -> dict | None:
    item = await repo.get_by_id(db_name, id)
    return item.model_dump(by_alias=True) if item else None


@serialized_inventory
async def create(db_name: str, data: dict) -> dict:
    code=str(data.get('code','')).strip().upper()
    if not code or not str(data.get('name','')).strip():raise HTTPException(422,'Enter a meal plan code and name.')
    if any(p.code.upper()==code for p in await repo.list_all(db_name)):raise HTTPException(409,'This meal plan already exists. Edit the saved plan.')
    data['code']=code
    item = await repo.create(db_name, data)
    return item.model_dump(by_alias=True)


@serialized_inventory
async def update(db_name: str, id: str, data: dict) -> dict | None:
    item = await repo.update(db_name, id, data)
    return item.model_dump(by_alias=True) if item else None


@serialized_inventory
async def delete(db_name: str, id: str) -> bool:
    return await repo.delete(db_name, id)

async def require_active(db_name, identity):
    from app.services.kalp_hotel.business_features import require_enabled
    await require_enabled(db_name, 'mealPlans')
    plan = await repo.get_by_id(db_name, identity)
    if not plan or not plan.active or plan.is_test or plan.sample_data:
        raise HTTPException(422, 'Choose an active meal plan in this hotel.')
    return plan
