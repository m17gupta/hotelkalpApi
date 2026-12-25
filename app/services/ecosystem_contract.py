from __future__ import annotations

from typing import Any


ECOSYSTEM_CONTRACT_VERSION = "1.0.0"
AI_CONTEXT_ENVELOPE_VERSION = "kalp-ai-context/1.0.0"
DECISION_ROUTER_VERSION = "kalp-decision-router/1.0.0"


def ai_adaptability_policy() -> dict[str, Any]:
    """Model-independent policy for AI consumption of ecosystem contracts."""
    return {
        "contractVersion": ECOSYSTEM_CONTRACT_VERSION,
        "contextEnvelopeVersion": AI_CONTEXT_ENVELOPE_VERSION,
        "providerIndependent": True,
        "authorities": {
            "definitionsPermissionsLifecycle": "BUSINESS_CORE",
            "compatibilityEvidence": "KALP_ADAPT",
            "reasoningProposals": "KALP_INTELLIGENCE",
            "approvedExecution": "KALP_OPERATIONS",
        },
        "allowedUses": [
            "inventory",
            "technical_explanation",
            "easy_explanation",
            "dependency_comparison",
            "missing_input_explanation",
            "draft_definition",
            "draft_work_order",
            "draft_content_or_configuration",
        ],
        "requiredContext": [
            "contractVersion",
            "canonicalIdentity",
            "definitionOrReleaseChecksum",
            "authority",
            "tenantScopeWhenApplicable",
            "actorPermissionScopeWhenApplicable",
            "evidenceReferences",
            "evidenceFreshness",
        ],
        "prohibitedAuthority": [
            "grant_permission",
            "select_tenant_database",
            "activate_entitlement",
            "promote_lifecycle",
            "publish_or_deploy",
            "alter_deterministic_score",
            "fabricate_or_upgrade_evidence",
            "learn_from_unapproved_outcome",
        ],
        "mutationPolicy": "TYPED_ACTION_AND_APPROVED_WORK_ORDER_REQUIRED",
        "learningPolicy": (
            "Only reviewed outcomes with before/after evidence, decision, result, "
            "rollback state and reviewer may enter governed learning context."
        ),
    }


def autofill_policy() -> dict[str, Any]:
    """Low-human-effort resolution order without weakening authority."""
    return {
        "contractVersion": ECOSYSTEM_CONTRACT_VERSION,
        "strategy": "DETERMINISTIC_FIRST_LLM_WHEN_UNSTRUCTURED",
        "resolutionOrder": [
            "selected_business_canonical_data",
            "approved_tenant_or_agency_configuration",
            "approved_package_defaults",
            "compatible_registered_options",
            "deterministic_rules_and_constraints",
            "llm_draft_with_citations",
            "human_input_only_when_authoritative_or_ambiguous",
        ],
        "decisionModes": {
            "autoApply": (
                "Reversible, non-sensitive values derived exactly from canonical data."
            ),
            "suggestAndConfirm": (
                "A compatible option is selected with rationale, provenance and alternatives."
            ),
            "draftOnly": (
                "LLM-generated text, mapping or configuration remains a cited proposal."
            ),
            "manualOnly": (
                "Credentials, legal facts, billing commitments, permission grants, "
                "destructive actions and production promotion."
            ),
        },
        "requiredSuggestionFields": [
            "field",
            "proposedValue",
            "mode",
            "sourceReferences",
            "rationale",
            "alternatives",
            "missingInputs",
            "verification",
        ],
        "rules": [
            "Never fabricate a business fact to complete a form.",
            "Never copy an entire template when compatible options can be composed.",
            "Prefer the smallest compatible set of modules, routes and data domains.",
            "Preserve an existing approved tenant value unless an explicit migration is accepted.",
            "An LLM proposal cannot become evidence, entitlement, permission or activation.",
            "Every unavailable autofill states what is missing, why, where to enter it and how to verify it.",
        ],
    }


def decision_routing_policy() -> dict[str, Any]:
    return {
        "routerVersion": DECISION_ROUTER_VERSION,
        "principle": "LOWEST_COST_SUFFICIENT_REASONER",
        "routingPhase": "RULES_AND_EVALUATION_ONLY",
        "selectionAuthority": "KALP_INTELLIGENCE",
        "businessCoreRole": (
            "Supply tenant-safe eligibility, authority, risk and budget constraints; "
            "do not select or invoke a provider."
        ),
        "learnedRouting": {
            "enabled": False,
            "reason": (
                "Kalp does not yet have a governed labelled outcome set proving "
                "task-specific quality, cost, latency and safety."
            ),
            "enableOnlyAfter": [
                "versioned evaluation fixtures exist for each routed task class",
                "accepted and rejected outcomes are evidence-linked",
                "small and advanced model quality thresholds are approved",
                "routing fallback and rollback behavior is runtime-verified",
                "tenant and period budgets are enforced outside prompts",
            ],
        },
        "routes": {
            "deterministicAuto": {
                "modelRequired": False,
                "useFor": [
                    "canonical value lookup",
                    "permission and entitlement evaluation",
                    "dependency and compatibility filtering",
                    "limit calculation",
                    "exact reversible autofill",
                ],
            },
            "deterministicSuggest": {
                "modelRequired": False,
                "useFor": [
                    "choose among registered compatible options",
                    "compose the smallest sufficient package",
                    "surface alternatives and missing inputs",
                ],
            },
            "lightweightLlmDraft": {
                "modelClass": "small_structured_reasoning",
                "useFor": [
                    "intent classification",
                    "field extraction and mapping",
                    "Technical and Easy explanations",
                    "evidence summarization",
                    "content, SEO and configuration drafts",
                    "triage of deterministic findings",
                ],
            },
            "advancedLlmDraftReview": {
                "modelClass": "advanced_reasoning",
                "useFor": [
                    "ambiguous cross-domain architecture proposal",
                    "migration and compatibility proposal",
                    "complex code-change work-order draft",
                ],
                "mutationAllowed": False,
                "humanReviewRequired": True,
            },
            "manualAuthoritativeInput": {
                "modelRequired": False,
                "useFor": [
                    "credentials",
                    "legal and regulatory facts",
                    "billing commitments",
                    "permission grants",
                    "irreversible actions",
                    "production promotion",
                ],
            },
            "missingInput": {
                "modelRequired": False,
                "useFor": ["required fact or option is unavailable"],
            },
        },
        "costControls": [
            "Cache decisions by canonical context checksum and policy version.",
            "Use schema-constrained outputs and reject unknown fields.",
            "Batch equivalent read-only classification and explanation work.",
            "Set per-action, tenant and period token/cost ceilings outside prompts.",
            "Do not escalate models merely because a small-model draft is stylistically imperfect.",
            "Provider and model identifiers remain configuration, not business logic.",
        ],
    }


def algorithmic_decision_policy() -> dict[str, Any]:
    return {
        "contractVersion": ECOSYSTEM_CONTRACT_VERSION,
        "principle": "MATH_OPTIMIZES_ONLY_WITHIN_PREAUTHORIZED_OPTIONS",
        "authorityBoundary": (
            "Business Core declares constraints and prohibited outcomes. "
            "Kalp Intelligence or infrastructure implements provider and worker routing."
        ),
        "algorithms": [
            {
                "key": "constraint-filter-and-topological-sort",
                "useFor": "dependency validation, compatible composition and migration order",
                "owner": "BUSINESS_CORE_OR_KALP_ADAPT",
            },
            {
                "key": "weighted-round-robin",
                "useFor": "share equivalent healthy worker or low-cost model capacity",
                "owner": "KALP_INTELLIGENCE_OR_INFRASTRUCTURE",
            },
            {
                "key": "rendezvous-hashing",
                "useFor": "stable tenant-to-worker, shard or cache placement with low churn",
                "owner": "INFRASTRUCTURE",
            },
            {
                "key": "set-cover-and-budgeted-selection",
                "useFor": "choose the smallest sufficient capability/module bundle",
                "owner": "BUSINESS_CORE_OR_KALP_ADAPT",
            },
            {
                "key": "bipartite-matching",
                "useFor": "map import fields, schemas, routes or connector attributes",
                "owner": "KALP_ADAPT",
            },
            {
                "key": "token-bucket-and-exponential-backoff",
                "useFor": "tenant/provider rate limits, retry fairness and cost protection",
                "owner": "KALP_INTELLIGENCE_OR_INFRASTRUCTURE",
            },
            {
                "key": "ewma-cusum-and-robust-outliers",
                "useFor": "lightweight drift, latency, failure and business-signal anomalies",
                "owner": "KALP_ADAPT_OR_KALP_OPERATIONS",
            },
            {
                "key": "bandit-with-guardrails",
                "useFor": "approved reversible experiments only; never permissions or authority",
                "owner": "DEFERRED_UNTIL_GOVERNED_EXPERIMENT_EVIDENCE",
            },
            {
                "key": "checksums-and-content-deduplication",
                "useFor": "cache reuse, replay protection, evidence identity and duplicate control",
                "owner": "SHARED_CONTRACT",
            },
        ],
        "infrastructureDelegation": [
            "Do not implement a production load balancer in Business Core.",
            "Use a mature gateway or infrastructure implementation for health, circuit breaking, retries and load distribution.",
            "Provider health never changes tenant entitlement, permission or business authority.",
            "Infrastructure choices emit telemetry and remain replaceable without a business-data migration.",
        ],
        "prohibitedUses": [
            "permission or role decisions",
            "tenant database selection from client input",
            "legal, billing or regulatory facts",
            "evidence promotion",
            "irreversible mutation",
            "production release approval",
        ],
    }


def select_decision_mode(
    *,
    exact_canonical_value: bool = False,
    compatible_registered_options: bool = False,
    unstructured_generation: bool = False,
    cross_domain_ambiguity: bool = False,
    authoritative_or_high_impact: bool = False,
) -> dict[str, Any]:
    """Choose the cheapest safe reasoning mode without executing the decision."""
    if authoritative_or_high_impact:
        mode = "manualAuthoritativeInput"
        rationale = "The decision changes authoritative or high-impact state."
    elif exact_canonical_value:
        mode = "deterministicAuto"
        rationale = "An exact canonical value exists; no model is needed."
    elif compatible_registered_options:
        mode = "deterministicSuggest"
        rationale = "Registered constraints can select and explain compatible options."
    elif cross_domain_ambiguity:
        mode = "advancedLlmDraftReview"
        rationale = "Cross-domain ambiguity needs an advanced proposal and human review."
    elif unstructured_generation:
        mode = "lightweightLlmDraft"
        rationale = "A small structured model is sufficient for the unstructured draft."
    else:
        mode = "missingInput"
        rationale = "No canonical value, compatible option or justified model task is available."
    policy = decision_routing_policy()["routes"][mode]
    return {
        "routerVersion": DECISION_ROUTER_VERSION,
        "mode": mode,
        "rationale": rationale,
        "modelRequired": bool(policy.get("modelRequired") or policy.get("modelClass")),
        "modelClass": policy.get("modelClass"),
        "mutationAllowed": False,
    }
