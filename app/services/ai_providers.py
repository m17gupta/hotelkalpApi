"""Reviewed provider ports for business AI. No automatic provider/model fallback.

Credentials and prompts stay inside the encrypted-credential/job boundary. Model
discovery verifies access only; it is never proof of quota, billing or generation.
Standard image requests are one 1024-square, medium-quality PNG.
"""
import base64
import binascii
import json

import httpx

from app.services.ai_google import GoogleAdapter, MODELS as GOOGLE_MODELS, Generation, ProviderFailure


def model(key, name, capability):
    return {"id": key, "name": name, "capabilities": [capability], "qualities": ["standard"]}


OPENAI_MODELS = {
    "gpt-6-luna": model("gpt-6-luna", "GPT-6 Luna", "text"),
    "gpt-image-2": model("gpt-image-2", "GPT Image 2", "image"),
}
ANTHROPIC_MODELS = {
    "claude-haiku-5-5": model("claude-haiku-5-5", "Claude Haiku 5.5", "text"),
    "claude-sonnet-5-5": model("claude-sonnet-5-5", "Claude Sonnet 5.5", "text"),
}
CATALOGS = {"google": GOOGLE_MODELS, "openai": OPENAI_MODELS, "anthropic": ANTHROPIC_MODELS}
PROVIDERS = [
    {"id": "openai", "label": "OpenAI", "capabilities": ["text", "image"]},
    {"id": "google", "label": "Google Gemini", "capabilities": ["text", "image"]},
    {"id": "anthropic", "label": "Anthropic Claude", "capabilities": ["text"]},
]


class RESTAdapter:
    """Bounded response streaming, fixed origins, no redirects or retries."""
    def __init__(self, transport=None):
        self.transport = transport

    def request(self, key, method, path, **kwargs):
        headers = ({"Authorization": f"Bearer {key}"} if self.provider == "openai" else
                   {"x-api-key": key, "anthropic-version": "2026-10-21"})
        try:
            with httpx.Client(transport=self.transport, timeout=75, follow_redirects=False) as client:
                with client.stream(method, self.origin + path, headers=headers, **kwargs) as response:
                    status = response.status_code
                    if status >= 500 or 300 <= status < 400 or status in (408, 409):
                        raise ProviderFailure("provider_outcome_unknown", uncertain=method == "POST")
                    if status >= 400:
                        raise ProviderFailure({401: "credential_rejected", 403: "access_denied", 404: "model_unavailable",
                                               429: "rate_limited", 402: "provider_billing_required"}.get(status, "provider_rejected"))
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > 24 * 1024 * 1024:
                            raise ProviderFailure("response_too_large", uncertain=method == "POST")
                    body = json.loads(content)
                    if not isinstance(body, dict):
                        raise ValueError("shape")
                    request_id = response.headers.get("x-request-id") or response.headers.get("request-id")
                    return body, request_id[:255] if request_id else None
        except (httpx.HTTPError, ValueError):
            raise ProviderFailure("provider_outcome_unknown", uncertain=method == "POST") from None

    def verify(self, key):
        found, after = {}, None
        for _ in range(20):
            params = {"limit": 100, **({"after_id": after} if after else {})} if self.provider == "anthropic" else {}
            body, _ = self.request(key, "GET", "/models", params=params)
            items = body.get("data")
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise ProviderFailure("invalid_model_catalog")
            for item in items:
                if item.get("id") in CATALOGS[self.provider]:
                    found[item["id"]] = dict(CATALOGS[self.provider][item["id"]])
            if not body.get("has_more"):
                return list(found.values())
            next_id = body.get("last_id")
            if self.provider != "anthropic" or not isinstance(next_id, str) or next_id == after:
                raise ProviderFailure("model_catalog_incomplete")
            after = next_id
        raise ProviderFailure("model_catalog_incomplete")

    def check(self, model_id, capability):
        if capability not in CATALOGS[self.provider].get(model_id, {}).get("capabilities", []):
            raise ProviderFailure("model_unavailable")

    def measured(self, body, images=0):
        usage = body.get("usage") or {}
        result = {label: usage[key] for label, key in (("inputTokens", "input_tokens"), ("outputTokens", "output_tokens"), ("totalTokens", "total_tokens"))
                  if type(usage.get(key)) is int and usage[key] >= 0}
        if "totalTokens" not in result and {"inputTokens", "outputTokens"} <= result.keys():
            result["totalTokens"] = result["inputTokens"] + result["outputTokens"]
        return {**result, "outputImages": images}


class OpenAIAdapter(RESTAdapter):
    provider, origin = "openai", "https://api.openai.com/v1"

    def generate(self, key, model, capability, prompt):
        self.check(model, capability)
        if capability == "image":
            body, request_id = self.request(key, "POST", "/images/generations", json={
                "model": model, "prompt": prompt, "n": 1, "size": "1024x1024", "quality": "medium", "output_format": "png"})
        else:
            body, request_id = self.request(key, "POST", "/responses", json={
                "model": model, "input": prompt, "max_output_tokens": 2048, "store": False})
        try:
            if capability == "image":
                outputs = [("image/png", base64.b64decode(item["b64_json"], validate=True)) for item in body.get("data", [])]
                if len(outputs) > 1:
                    raise ValueError("unexpected image count")
            else:
                outputs = [("text/plain", part["text"].encode()) for item in body.get("output", []) if item.get("type") == "message"
                           for part in item.get("content", []) if part.get("type") == "output_text" and part.get("text")]
            return Generation(outputs, self.measured(body, len(outputs) if capability == "image" else 0), request_id, body.get("model") or model)
        except (KeyError, TypeError, ValueError, AttributeError, binascii.Error):
            raise ProviderFailure("response_unreadable", uncertain=True) from None


class AnthropicAdapter(RESTAdapter):
    provider, origin = "anthropic", "https://api.anthropic.com/v1"

    def generate(self, key, model, capability, prompt):
        self.check(model, capability)
        body, request_id = self.request(key, "POST", "/messages", json={
            "model": model, "max_tokens": 2048, "messages": [{"role": "user", "content": prompt}]})
        try:
            outputs = [("text/plain", part["text"].encode()) for part in body.get("content", []) if part.get("type") == "text" and part.get("text")]
            return Generation(outputs, self.measured(body), request_id, body.get("model") or model)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ProviderFailure("response_unreadable", uncertain=True) from None


def adapter_for(provider):
    constructor = {"google": GoogleAdapter, "openai": OpenAIAdapter, "anthropic": AnthropicAdapter}.get(provider)
    if constructor is None:
        raise ProviderFailure("provider_unavailable")
    return constructor()
