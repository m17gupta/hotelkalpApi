"""Platform ownership of canonical AI activation; never a second grant store."""
from fastapi import HTTPException
import json
from app.services.agent_policy import PLATFORM

AI_ACTIVATION_CODES = frozenset({
    "tenant-ai-governance", "ai.connections.byok", "ai.text.generate",
    "ai.image.generate", "ai.video.generate",
})


def can_manage_activation(session):
    return bool(session and session.user_id and session.role in PLATFORM
                and "platform.tenants.manage" in (session.permissions or []))


def require_activation_authority(session):
    if not can_manage_activation(session):
        raise HTTPException(403, "Only Platform Admin can allocate or activate AI. Business administrators can configure enabled AI connections and preferences.")


def guard_activation_change(session, before, after):
    """Protect exact values and removals on broad Blueprint compatibility writes."""
    def activation(document):
        features = (document.get("platform") or {}).get("features") or {}
        return {code: features[code] for code in AI_ACTIVATION_CODES if code in features}
    if json.dumps(activation(before or {}), sort_keys=True) != json.dumps(activation(after or {}), sort_keys=True):
        require_activation_authority(session)
