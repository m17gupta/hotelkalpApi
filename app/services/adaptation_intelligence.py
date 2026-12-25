from __future__ import annotations

import json
import os
from typing import Any

from app.core.openai_client import get_openai_client


class AdaptationIntelligenceUnavailable(RuntimeError):
    pass


def generate_proposal(context: dict[str, Any]) -> dict[str, Any]:
    """Explain deterministic evidence and propose work; never calculate a score."""
    client = get_openai_client()
    if client is None:
        raise AdaptationIntelligenceUnavailable(
            "Kalp Intelligence is not configured. Add the approved server-side OpenAI provider before generating proposals."
        )
    # Keep the deployment-tested default; operators can advance it through the
    # server-only model setting after provider entitlement is verified.
    model = os.getenv("KALP_ADAPT_INTELLIGENCE_MODEL", "gpt-5.5").strip()
    try:
        response = client.chat.completions.create(
            model=model,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "kalp_adaptation_proposal",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["summary", "recommendedNextStep", "workItems"],
                        "properties": {
                            "summary": {"type": "string"},
                            "recommendedNextStep": {"type": "string"},
                            "workItems": {
                                "type": "array",
                                "maxItems": 12,
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": [
                                        "title", "owner", "rationale", "evidenceRefs",
                                        "featurePack", "riskClass",
                                    ],
                                    "properties": {
                                        "title": {"type": "string"},
                                        "owner": {
                                            "enum": [
                                                "NestCraft Engineering", "Kalp Adapt", "Kalp Operations",
                                                "Business Core", "Business Owner", "Accessibility QA",
                                                "Privacy Reviewer", "Studio/KCP Workstream",
                                            ]
                                        },
                                        "rationale": {"type": "string"},
                                        "evidenceRefs": {
                                            "type": "array",
                                            "items": {"type": "string"},
                                        },
                                        "featurePack": {"type": "string"},
                                        "riskClass": {"type": "string"},
                                    },
                                },
                            },
                        },
                    },
                },
            },
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are Kalp Intelligence, a governed SaaS adaptation planner. "
                        "Use only supplied evidence and owner declarations. Never calculate, alter, "
                        "estimate or reinterpret the numeric score. Never claim runtime proof from "
                        "repository or database presence. Return JSON with summary, recommendedNextStep "
                        "and workItems. Each work item must contain title, owner, rationale, evidenceRefs, "
                        "featurePack and riskClass. Owners must be named workstreams from the response "
                        "schema, never database or authority values. Evidence references must point to "
                        "supplied rule IDs, checksums or evidence paths. Proposals are non-mutating and "
                        "require approval."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(context, sort_keys=True, default=str),
                },
            ],
        )
        raw = response.choices[0].message.content or "{}"
        parsed = json.loads(raw)
    except Exception as exc:
        raise AdaptationIntelligenceUnavailable(
            "Kalp Intelligence could not produce a governed proposal with the configured provider and model."
        ) from exc
    work_items = parsed.get("workItems")
    if not isinstance(parsed.get("summary"), str) or not isinstance(
        parsed.get("recommendedNextStep"), str
    ) or not isinstance(work_items, list):
        raise AdaptationIntelligenceUnavailable(
            "Kalp Intelligence returned an invalid proposal contract."
        )
    return {
        "status": "proposal_only",
        "generatedBy": "kalp-intelligence",
        "model": model,
        "scoreAuthority": "kalp-adapt-only",
        "summary": parsed["summary"][:2000],
        "recommendedNextStep": parsed["recommendedNextStep"][:1000],
        "workItems": [
            {
                "title": str(item.get("title") or "")[:300],
                "owner": str(item.get("owner") or "")[:160],
                "rationale": str(item.get("rationale") or "")[:2000],
                "evidenceRefs": [str(value)[:500] for value in item.get("evidenceRefs") or []][:30],
                "featurePack": str(item.get("featurePack") or "")[:120],
                "riskClass": str(item.get("riskClass") or "")[:40],
            }
            for item in work_items
            if isinstance(item, dict)
        ][:12],
    }
