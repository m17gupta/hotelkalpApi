from datetime import UTC, datetime

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database

BLUEPRINT_COLLECTION = "business_blueprints_v2"
BLUEPRINT_DOCUMENT_KEY = "blueprint"


async def put_tags(
    *,
    tenant_slug: str,
    database_name: str | None,
    tags: list[str],
) -> list[str]:
    db = get_runtime_motor_database(get_settings(), database_name=database_name)
    now = datetime.now(tz=UTC).isoformat()
    await db[BLUEPRINT_COLLECTION].update_one(
        {},
        {
            "$addToSet": {"tags": {"$each": tags}},
            "$set": {"audit.updatedAt": now},
            "$setOnInsert": {
                "tenant.slug": tenant_slug,
            },
        },
        upsert=True,
    )
    doc = await db[BLUEPRINT_COLLECTION].find_one(
        {},
        {"tags": 1},
    )
    return doc.get("tags", []) if doc else []


async def remove_tag(
    *,
    tenant_slug: str,
    database_name: str | None,
    tag: str,
) -> list[str]:
    db = get_runtime_motor_database(get_settings(), database_name=database_name)
    now = datetime.now(tz=UTC).isoformat()
    await db[BLUEPRINT_COLLECTION].update_one(
        {},
        {
            "$pull": {"tags": tag},
            "$set": {"audit.updatedAt": now},
        },
    )
    doc = await db[BLUEPRINT_COLLECTION].find_one(
        {},
        {"tags": 1},
    )
    return doc.get("tags", []) if doc else []


async def delete_tags(
    *,
    tenant_slug: str,
    database_name: str | None,
) -> None:
    db = get_runtime_motor_database(get_settings(), database_name=database_name)
    now = datetime.now(tz=UTC).isoformat()
    await db[BLUEPRINT_COLLECTION].update_one(
        {},
        {
            "$unset": {"tags": ""},
            "$set": {"audit.updatedAt": now},
        },
    )


async def edit_tag(
    *,
    tenant_slug: str,
    database_name: str | None,
    old_tag: str,
    new_tag: str,
) -> list[str]:
    db = get_runtime_motor_database(get_settings(), database_name=database_name)
    now = datetime.now(tz=UTC).isoformat()
    await db[BLUEPRINT_COLLECTION].update_one(
        {"tags": old_tag},
        {
            "$set": {"tags.$": new_tag, "audit.updatedAt": now},
        },
    )
    doc = await db[BLUEPRINT_COLLECTION].find_one(
        {},
        {"tags": 1},
    )
    return doc.get("tags", []) if doc else []
