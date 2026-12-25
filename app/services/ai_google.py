"""Bounded Gemini REST adapter. No retries, fallback models, or consumer sessions.

Verification lists models; it is not a generation/billing/quota guarantee.
Registry entries are reviewed against official model docs, not inferred from names.
"""
import base64
import binascii
from dataclasses import dataclass
import httpx

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
MODELS = {
    "gemini-3.5-flash-lite": {"id": "gemini-3.5-flash-lite", "name": "Gemini 3.5 Flash-Lite", "capabilities": ["text"], "qualities": ["standard"]},
    "gemini-2.5-flash-image": {"id": "gemini-2.5-flash-image", "name": "Gemini 2.5 Flash Image", "capabilities": ["image"], "qualities": ["standard"]},
}


class ProviderFailure(Exception):
    def __init__(self, code, *, uncertain=False):
        self.code, self.uncertain = code, uncertain
        super().__init__(code)  # Never attach provider bodies, URLs or credentials.


@dataclass
class Generation:
    outputs: list[tuple[str, bytes]]
    usage: dict
    request_id: str | None
    model_version: str | None


class GoogleAdapter:
    def __init__(self, transport=None):
        self.transport = transport

    def _request(self, key, method, path, **kwargs):
        try:
            with httpx.Client(transport=self.transport, timeout=75, follow_redirects=False) as client:
                response = client.request(method, BASE_URL + path, headers={"x-goog-api-key": key}, **kwargs)
            if response.status_code >= 500 or 300 <= response.status_code < 400 or response.status_code in (408, 409):
                raise ProviderFailure("provider_outcome_unknown", uncertain=method == "POST")
            if response.status_code >= 400:
                code = {401: "credential_rejected", 403: "access_denied", 404: "model_unavailable", 429: "rate_limited", 402: "provider_billing_required"}.get(response.status_code, "provider_rejected")
                raise ProviderFailure(code)
            if len(response.content) > 24 * 1024 * 1024:
                raise ProviderFailure("response_too_large", uncertain=method == "POST")
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("shape")
            return body
        except (httpx.HTTPError, ValueError):
            raise ProviderFailure("provider_outcome_unknown", uncertain=method == "POST") from None

    def verify(self, key):
        found, token = {}, None
        for _ in range(20):
            body = self._request(key, "GET", "/models", params={"pageSize": 1000, **({"pageToken": token} if token else {})})
            if not isinstance(body.get("models"), list):
                raise ProviderFailure("invalid_model_catalog")
            for item in body["models"]:
                model = str(item.get("name", "")).removeprefix("models/")
                if model in MODELS and "generateContent" in item.get("supportedGenerationMethods", []):
                    found[model] = dict(MODELS[model])
            token = body.get("nextPageToken")
            if not token:
                return list(found.values())
        raise ProviderFailure("model_catalog_incomplete")

    def generate(self, key, model, capability, prompt, *, grounded=False):
        if model not in MODELS or capability not in MODELS[model]["capabilities"]:
            raise ProviderFailure("model_unavailable")
        config = {"candidateCount": 1, "maxOutputTokens": 2048 if capability == "text" else 8192}
        if capability == "image":
            config["responseModalities"] = ["TEXT", "IMAGE"]
        body = self._request(key, "POST", f"/models/{model}:generateContent", json={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": config,
            **({"tools":[{"google_search":{}}]} if grounded and capability == 'text' else {}),
        })
        outputs = []
        try:
            for candidate in body.get("candidates", []):
                for part in candidate.get("content", {}).get("parts", []):
                    if part.get("thought"):
                        continue
                    if isinstance(part.get("text"), str) and part["text"]:
                        outputs.append(("text/plain", part["text"].encode()))
                    inline = part.get("inlineData") or {}
                    if inline.get("mimeType") in {"image/png", "image/jpeg", "image/webp"}:
                        outputs.append((inline["mimeType"], base64.b64decode(inline["data"], validate=True)))
            usage = body.get("usageMetadata") or {}
            measured = {name: usage[source] for name, source in {
                "inputTokens": "promptTokenCount", "outputTokens": "candidatesTokenCount",
                "totalTokens": "totalTokenCount", "thoughtTokens": "thoughtsTokenCount",
            }.items() if type(usage.get(source)) is int and usage[source] >= 0}
            measured["outputImages"] = sum(mime.startswith("image/") for mime, _ in outputs)
            if grounded:
                metadata=(body.get('candidates') or [{}])[0].get('groundingMetadata') or {}
                from urllib.parse import urlsplit
                sources=[]
                for chunk in metadata.get('groundingChunks',[])[:50]:
                    web=chunk.get('web') or {}; url=str(web.get('uri') or '')
                    try: parsed=urlsplit(url)
                    except ValueError: continue
                    if parsed.scheme=='https' and parsed.hostname and not parsed.username and not parsed.password:
                        sources.append({'url':url[:2048],'title':str(web.get('title') or parsed.hostname)[:240]})
                measured.update(grounded=bool(sources),sources=sources,searchSuggestions=str((metadata.get('searchEntryPoint') or {}).get('renderedContent') or '')[:50000])
            return Generation(outputs, measured, body.get("responseId"), body.get("modelVersion"))
        except (KeyError, TypeError, ValueError, AttributeError, binascii.Error):
            raise ProviderFailure("response_unreadable", uncertain=True) from None

    def research_events(self,key,model,prompt):
        return self.generate(key,model,'text',prompt,grounded=True)
