"""Business-owned drafting configuration inside the existing AI context."""
from fastapi import HTTPException
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from app.db.mongo import get_runtime_mongo_database
from app.schemas.ai_connections import AIDraftingPreferences
from app.services.ai_connections import permission
from app.services.blueprint_v2 import BlueprintService, BlueprintVersionConflict


def context(svc):
    permission(svc.session, "ai.connections.read")
    policy = svc.policy()
    service = BlueprintService(get_runtime_mongo_database(svc.settings, database_name=svc.tenant.mongo_db_name))
    blueprint = service.get(svc.tenant_id)
    ceiling = min(16000, policy["agent"]["maxInputChars"])
    return service, blueprint, policy, ceiling


def read(svc):
    _, blueprint, policy, ceiling = context(svc)
    raw = blueprint.aiContext.model_dump().get("draftingPreferences") if blueprint else None
    try:
        preferences = AIDraftingPreferences.model_validate(raw or {"maxInputChars": min(4000, ceiling)})
    except ValidationError:
        raise HTTPException(503, "Saved AI preferences need administrator review.") from None
    return {"contractVersion": 1, "businessId": svc.tenant_id,
            "version": blueprint.metadata.blueprintVersion if blueprint else None,
            "canManage": bool(blueprint and policy["enabled"] and "ai.defaults.manage" in (svc.session.permissions or [])),
            "preferences": preferences.model_dump(), "maxInputCharsCeiling": ceiling,
            "source": "business_blueprints_v2.aiContext.draftingPreferences"}


def save(svc, payload):
    permission(svc.session, "ai.defaults.manage")
    service, blueprint, policy, ceiling = context(svc)
    if not blueprint or not policy["enabled"]:
        raise HTTPException(403, "Platform Admin must enable entitled AI before business preferences can be changed.")
    if payload.preferences.maxInputChars > ceiling:
        raise HTTPException(422, "The input limit exceeds the inherited platform or agency ceiling.")
    ai_context = blueprint.aiContext.model_dump(mode="json")
    ai_context["draftingPreferences"] = payload.preferences.model_dump()
    try:
        service.patch_sections(tenant_id=svc.tenant_id, actor_id=svc.actor,
            sections={"aiContext": ai_context}, expected_version=payload.expectedVersion)
    except BlueprintVersionConflict:
        raise HTTPException(409, "AI preferences changed. Reload before saving.") from None
    except PyMongoError:
        raise HTTPException(503, "AI preferences save could not be confirmed. Reload before trying again.") from None
    return read(svc)
