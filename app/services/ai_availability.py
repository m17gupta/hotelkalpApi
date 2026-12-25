"""Action-local availability projection, never an activation or health grant."""
from app.services.ai_activation import can_manage_activation


def project(svc, policy, connections, managed):
    permissions = set(svc.session.permissions or [])
    setup = "ai_connections" if {"ai.connections.read", "ai.connections.manage"} <= permissions else None
    activation = "ai_usage" if can_manage_activation(svc.session) and "ai.connections.read" in permissions else None
    result = {}
    for key in ("text", "image", "video", "contentDraft", "sectionProposal"):
        structured = key in {"contentDraft", "sectionProposal"}
        capability = "text" if structured else key
        eligible_connections = [c for c in connections if not structured or c.get("provider") == "openai"]
        eligible_managed = [c for c in managed if not structured or c.get("provider") == "openai"]
        state, reason, target = "available", "Eligible for a reviewed request. Provider health is checked only by an actual task.", None
        if "ai.jobs.generate" not in permissions:
            state, reason = "permission_denied", "Your role cannot generate AI drafts. Ask your business administrator for access."
        elif key == "contentDraft" and "publishing.pages.read" not in permissions:
            state, reason = "permission_denied", "Your role cannot read CMS pages. Ask your business administrator for access."
        elif key == "sectionProposal" and "templates.read" not in permissions:
            state, reason = "permission_denied", "Your role cannot read website drafts. Ask your business administrator for access."
        elif not policy["enabled"]:
            state, reason, target = "module_disabled", "The AI module is disabled by package or platform policy. Platform Admin must review activation.", activation
        elif capability not in policy["capabilities"]:
            state, reason, target = "feature_disabled", "This AI feature is disabled by package or platform policy. Platform Admin must review activation.", activation
        elif capability == "video":
            state, reason = "unsupported", "Video generation is not supported by the shared AI service."
        elif not policy["runtimeAvailable"]:
            state, reason = "runtime_unavailable", "AI configuration could not be read. Reload or contact the platform administrator."
        else:
            own = policy["byokEnabled"] and any(c["state"] == "verified" and any(capability in m["capabilities"] for m in c["models"]) for c in eligible_connections)
            platform = policy["managedEnabled"] and any(c["state"] == "configured" and any(capability in m["capabilities"] for m in c["models"]) for c in eligible_managed)
            if not own and not platform:
                state, reason, target = "configuration_missing", "No eligible connection and model are configured for this task.", setup
        result[key] = {"state": state, "reason": reason, "settingsTarget": target, "providerHealth": "not_checked"}
    return result
