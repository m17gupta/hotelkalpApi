"""
Email theme service.

Reads/writes ``payload.email_theme`` inside the ``business_blueprints``
MongoDB document, exactly like the admin-theme pattern.

The *default_theme* dict from ``app.utlis.template`` is used as the
fallback when no custom config has been saved yet.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from bson import ObjectId
from pymongo import ReturnDocument

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.services.errors import NotFoundError
from app.utlis.template import default_theme

BLUEPRINT_COLLECTION = "email_themes"
BLUEPRINT_DOCUMENT_KEY = "email_theme"
EMAIL_THEME_PAYLOAD_KEY = "email_theme"


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

async def get_email_theme_for_tenant(
    *,
    tenant_slug: str,
    database_name: str | None,
) -> dict[str, Any]:
    """Return the stored email theme or the hard-coded default."""
    db = get_runtime_motor_database(get_settings(), database_name=database_name)
    blueprint = await db[BLUEPRINT_COLLECTION].find_one(
        {"document_key": BLUEPRINT_DOCUMENT_KEY}
    )
    if blueprint is None:
        raise NotFoundError(f"Blueprint not found for tenant '{tenant_slug}'.")

    payload: dict[str, Any] = (
        blueprint.get("payload")
        if isinstance(blueprint.get("payload"), dict)
        else {}
    )
    email_theme = payload.get(EMAIL_THEME_PAYLOAD_KEY)
    if not isinstance(email_theme, dict) or not email_theme:
        # Return the default theme (deep-copy to avoid mutation)
        import copy
        return copy.deepcopy(default_theme)

    return email_theme


async def update_email_theme_for_tenant(
    *,
    database_name: str | None,
    theme_payload: dict[str, Any],
    actor_email: str | None,
) -> dict[str, Any]:
    """Persist the email theme under ``payload.email_theme``."""
    db = get_runtime_motor_database(get_settings(), database_name=database_name)

    update_fields: dict[str, Any] = {
        f"payload.{EMAIL_THEME_PAYLOAD_KEY}": theme_payload,
        "updatedAt": datetime.now(tz=UTC).isoformat(),
    }

    result = await db[BLUEPRINT_COLLECTION].find_one(
        {"document_key": BLUEPRINT_DOCUMENT_KEY},
    )
   
    if result is None:
        data = await db[BLUEPRINT_COLLECTION].insert_one(
            {
                "document_key": BLUEPRINT_DOCUMENT_KEY,
                "payload": {"email_theme": theme_payload},
                "updatedAt": datetime.now(tz=UTC).isoformat(),
            }
        )
        
        return theme_payload

    result = await db[BLUEPRINT_COLLECTION].find_one_and_update(
        {"document_key": BLUEPRINT_DOCUMENT_KEY},
        {"$set": update_fields},
        return_document=ReturnDocument.AFTER,
    )

    saved_payload: dict[str, Any] = (
        result.get("payload")
        if isinstance(result.get("payload"), dict)
        else {}
    )

    data2 = saved_payload.get(EMAIL_THEME_PAYLOAD_KEY, theme_payload)
    return data2
