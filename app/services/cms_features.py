"""Shared website preferences in the existing versioned Business Blueprint.

Website package entitlement, business choice and operator permission are separate.
Missing preferences retain legacy website behavior; reads never seed records.
"""
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database

FEATURES = ("blogs", "testimonials", "forms")


def preferences(document):
    config = (((document or {}).get("verticals") or {}).get("cms") or {}).get("configuration") or {}
    stored = config.get("features") or {}
    return {key: stored.get(key) is not False for key in FEATURES}


async def enabled(database_name, feature):
    if not database_name:
        raise HTTPException(409, "Select a business before using website content.")
    database = get_runtime_motor_database(get_settings(), database_name=database_name)
    document = await database["business_blueprints_v2"].find_one({}, {"verticals.cms.configuration.features": 1})
    return preferences(document)[feature]


async def require_enabled(database_name, feature):
    if not await enabled(database_name, feature):
        raise HTTPException(403, f"Website {feature} are disabled for this business. Existing records are preserved.")
