"""Read-only authenticated Intelligence compatibility, not provider health."""
import httpx
from app.services.ai_connections import permission


def inspect(svc, authorization):
    permission(svc.session, "ai.connections.read")
    permission(svc.session, "ai.jobs.generate")
    from app.services.ai_content_drafts import access
    read = "publishing.pages.read" if "publishing.pages.read" in svc.session.permissions else "templates.read"
    access(svc, read)
    base = {"contractVersion": 1, "businessId": svc.tenant_id, "providerHealth": "not_checked",
        "providerGenerationTested": False, "settingsTarget": None, "workflows": {}}
    url = getattr(svc.settings, "intelligence_api_url", "")
    if not url or not authorization.startswith("Bearer "):
        return {**base, "state": "configuration_missing", "reason": "Authenticated Intelligence connectivity is not configured."}
    try:
        with httpx.Client(timeout=5, follow_redirects=False) as client:
            response = client.get(url.rstrip("/") + "/v1/ai/draft-contracts", headers={"Authorization": authorization, "Accept": "application/json"})
        if response.status_code in (401, 403):
            return {**base, "state": "permission_denied", "reason": "Intelligence rejected the scoped session. Platform Operations must check shared authentication and permissions."}
        if response.status_code == 404:
            return {**base, "state": "incompatible", "reason": "The configured runtime does not expose governed draft contracts. Check the KalpBodh entrypoint and release."}
        if response.status_code != 200 or len(response.content) > 12000:
            raise ValueError("response")
        value = response.json()
        if value.get("contractVersion") != 1 or value.get("tenantId") != svc.tenant_id or value.get("service") != "kalpbodh-governed-drafts" or value.get("executionOwner") != "business_api_shared_jobs" or value.get("providerHealth") != "not_checked":
            raise ValueError("contract")
        workflows = value.get("workflows")
        if not isinstance(workflows, dict) or not workflows:
            raise ValueError("workflows")
        allowed = {"contentDraft": "publishing.pages.read", "sectionProposal": "templates.read"}
        cleaned = {}
        for key, item in workflows.items():
            if key not in allowed or allowed[key] not in svc.session.permissions or not isinstance(item, dict) or item.get("contractVersion") != 1 or item.get("providers") != ["openai"]:
                raise ValueError("workflow")
            expected = ["rewrite", "translate"] if key == "contentDraft" else ["rewrite"]
            if item.get("tasks") != expected or (key == "sectionProposal" and item.get("checksumAlgorithm") != "kalp-canonical-json/1"):
                raise ValueError("tasks")
            cleaned[key] = {"contractVersion": 1, "tasks": expected, "providers": ["openai"]}
        return {**base, "state": "contract_ready", "workflows": cleaned,
            "reason": "Authenticated draft contracts responded. Provider generation, credits and live data saves were not tested."}
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return {**base, "state": "runtime_unavailable", "reason": "The draft service response could not be verified. No provider request was sent."}
