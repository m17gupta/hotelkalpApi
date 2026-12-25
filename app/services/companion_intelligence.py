from __future__ import annotations

from typing import Any

import httpx

from app.core.config import Settings


class CompanionIntelligenceUnavailable(RuntimeError):
    pass


def respond(settings: Settings, payload: dict[str, Any]) -> dict[str, Any]:
    if not settings.canvas_internal_token:
        raise CompanionIntelligenceUnavailable("Kalp Intelligence internal identity is not configured.")
    try:
        response = httpx.post(
            f"{settings.intelligence_api_url.rstrip('/')}/v1/companion/respond",
            headers={"Authorization": f"Bearer {settings.canvas_internal_token}"},
            json=payload,
            timeout=httpx.Timeout(connect=5.0, read=90.0, write=10.0, pool=5.0),
        )
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise CompanionIntelligenceUnavailable("Kalp Intelligence Companion response is unavailable.") from exc
    if not isinstance(body, dict) or not isinstance(body.get("content"), str):
        raise CompanionIntelligenceUnavailable("Kalp Intelligence returned an invalid Companion response.")
    return body
