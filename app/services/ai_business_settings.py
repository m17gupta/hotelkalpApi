"""AI controls are a projection of canonical Blueprint feature activation.

No second AI enable flag, wallet or credentials store. Changing use does not
delete saved integrations/defaults/history or weaken inherited restrictions.
"""
from fastapi import HTTPException
from pymongo.errors import PyMongoError

from app.db.mongo import get_runtime_mongo_database
from app.services.blueprint_v2 import BlueprintService, BlueprintVersionConflict
from app.services.capability_policy import tenant_capability_policy, clear_business_controls_cache, clear_capability_policy_cache
from app.services.ai_activation import can_manage_activation, require_activation_authority

FIELDS = {"enabled": "tenant-ai-governance", "imageGenerationEnabled": "ai.image.generate",
          "textGenerationEnabled": "ai.text.generate", "ownConnectionsEnabled": "ai.connections.byok"}


def read(svc):
    from app.services.ai_connections import permission, now
    permission(svc.session, "ai.connections.read")
    policy, account = tenant_capability_policy(svc.db, svc.tenant)
    blueprint = BlueprintService(get_runtime_mongo_database(svc.settings, database_name=svc.tenant.mongo_db_name)).get(svc.tenant_id)
    features = blueprint.platform.features if blueprint else {}
    configured = {field: features.get(code) is True for field, code in FIELDS.items()}
    configured["enabled"] = bool(blueprint) and features.get("tenant-ai-governance") is True
    return {"contractVersion": 1, "businessId": svc.tenant_id, "syncedAt": now(),
            "version": blueprint.metadata.blueprintVersion if blueprint else None,
            "source": "business_blueprints_v2.platform.features", "configured": configured,
            "canManage": bool(blueprint and account and policy["canConfigure"] and can_manage_activation(svc.session)),
            "activationAuthority": "platform_admin",
            "effective": svc.policy(), "grantedCapabilities": [code for code in FIELDS.values() if code in policy["grantedCodes"]],
            "purchase": {"available": False, "reason": "Self-service credit checkout is not configured. Your billing administrator manages plans and credit funding.",
                         "billingPath": "/platform/commercial/current", "walletAuthority": "commercial"}}


def save(svc, payload):
    require_activation_authority(svc.session)
    policy, account = tenant_capability_policy(svc.db, svc.tenant)
    if not account or not policy["canConfigure"]:
        raise HTTPException(409, "An active business package is required to change AI usage.")
    values = payload.model_dump(exclude={"expectedVersion"})
    for field, code in FIELDS.items():
        if values[field] and code not in policy["grantedCodes"]:
            raise HTTPException(403, "Your business package does not grant: " + code)
    service = BlueprintService(get_runtime_mongo_database(svc.settings, database_name=svc.tenant.mongo_db_name))
    blueprint = service.get(svc.tenant_id)
    if not blueprint:
        raise HTTPException(409, "Business settings are not initialized. Ask your administrator to finish setup.")
    platform = blueprint.platform.model_dump(mode="json")
    platform["features"] = {**platform["features"], **{code: values[field] for field, code in FIELDS.items()}}
    try:
        service.patch_sections(tenant_id=svc.tenant_id, actor_id=svc.actor, sections={"platform": platform}, expected_version=payload.expectedVersion)
    except BlueprintVersionConflict:
        raise HTTPException(409, "AI settings changed. Reload before saving.") from None
    except PyMongoError:
        # Blueprint may have committed before its audit/projection failed.
        raise HTTPException(503, "AI settings save could not be confirmed. Reload to check the saved state before trying again.") from None
    finally:
        clear_business_controls_cache(svc.tenant.slug)
        clear_capability_policy_cache(svc.tenant_id)
        from app.services.features.resolver import invalidate_feature_cache
        invalidate_feature_cache(svc.tenant_id)
        invalidate_feature_cache(svc.tenant.slug)
    return read(svc)
