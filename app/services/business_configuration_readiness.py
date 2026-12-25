from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable


CONTRACT_VERSION = "business-configuration-readiness/v1"


def _path(value: Any, *parts: str) -> Any:
    current = value
    for part in parts:
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, tuple, set)):
        return bool(value)
    return True


def _fingerprint(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return f"sha256:{hashlib.sha256(canonical.encode()).hexdigest()}"


def project_business_configuration_readiness(
    *,
    tenant_slug: str,
    display_name: str,
    admin_email: str | None,
    blueprint: dict[str, Any] | None,
    domains: Iterable[Any] = (),
) -> dict[str, Any]:
    """Derive business-facing readiness without exposing secrets or DB identity."""

    source = blueprint or {}
    business = source.get("business") if isinstance(source.get("business"), dict) else {}
    contact = business.get("contact") if isinstance(business.get("contact"), dict) else {}
    communications = contact.get("communications") if isinstance(contact.get("communications"), dict) else {}
    contact_info = contact.get("contactInfo") if isinstance(contact.get("contactInfo"), dict) else {}
    brand = business.get("brand") if isinstance(business.get("brand"), dict) else {}
    localization = source.get("localization") if isinstance(source.get("localization"), dict) else {}
    experience = source.get("experience") if isinstance(source.get("experience"), dict) else {}
    public_experience = experience.get("public") if isinstance(experience.get("public"), dict) else {}
    seo = source.get("seo") if isinstance(source.get("seo"), dict) else {}
    integrations = source.get("integrations") if isinstance(source.get("integrations"), dict) else {}

    domain_rows = list(domains)
    active_domains = [row for row in domain_rows if bool(getattr(row, "active", row.get("active", False) if isinstance(row, dict) else False))]
    verified_domains = [
        row
        for row in active_domains
        if str(getattr(row, "ssl_status", row.get("ssl_status", "") if isinstance(row, dict) else "")).lower()
        in {"ready", "active", "verified", "issued"}
    ]

    checks: list[dict[str, Any]] = []

    def check(
        key: str,
        label: str,
        ready: bool,
        *,
        importance: str,
        authority: str,
        ui_location: str,
        missing_input: str,
        why: str,
        verify: str,
    ) -> None:
        checks.append(
            {
                "key": key,
                "label": label,
                "status": "ready" if ready else "attention",
                "importance": importance,
                "authority": authority,
                "uiLocation": f"/{tenant_slug}/settings/{ui_location}",
                "missingInput": None if ready else missing_input,
                "why": None if ready else why,
                "verify": verify,
            }
        )

    check(
        "identity",
        "Business identity",
        _present(business.get("name") or display_name)
        and _present(business.get("industry"))
        and _present(business.get("businessType")),
        importance="required",
        authority="business-blueprint-v2.business",
        ui_location="business-identity?tab=business-profile",
        missing_input="Business name, industry and business type",
        why="Kalp needs one unambiguous business identity for Admin, website, SEO and AI context.",
        verify="Reload Business Profile and confirm all three values remain visible.",
    )
    check(
        "contact",
        "Primary contact",
        _present(communications.get("primaryEmail") or admin_email)
        and _present(contact_info.get("primaryPhone")),
        importance="required",
        authority="business-blueprint-v2.business.contact",
        ui_location="business-identity?tab=business-profile",
        missing_input="Primary business email and phone",
        why="Publishing, customer communication and operational escalation require verified contact values.",
        verify="Reload Business Profile and confirm the email and phone are unchanged.",
    )
    check(
        "brand",
        "Brand identity",
        _present(brand.get("tagline")) and _present(brand.get("logoRef")),
        importance="required",
        authority="business-blueprint-v2.business.brand",
        ui_location="business-identity?tab=brand-assets",
        missing_input="Approved tagline and primary logo",
        why="Admin, templates and website fronts need a consistent business identity.",
        verify="Reload Theme Style and confirm the approved logo and tagline preview.",
    )
    check(
        "localization",
        "Language and currency",
        _present(localization.get("defaultLanguage"))
        and _present(localization.get("defaultCurrency"))
        and _present(localization.get("timezone")),
        importance="required",
        authority="business-blueprint-v2.localization",
        ui_location="business-identity?tab=localisation",
        missing_input="Default language, currency and timezone",
        why="Dates, prices, content and notifications must resolve consistently for the business.",
        verify="Reload Localisation and confirm the defaults remain selected.",
    )
    check(
        "domain",
        "Domain and SSL",
        bool(verified_domains),
        importance="recommended",
        authority="control-plane.tenant-website-domains",
        ui_location="system-access?tab=domains-routing",
        missing_input="Active verified domain with SSL",
        why="A configured hostname alone does not prove that the public route is secure and usable.",
        verify="Open Domains & Routing and confirm one active primary domain reports verified SSL.",
    )
    check(
        "experience",
        "Public experience",
        _present(public_experience.get("templateRef")),
        importance="required",
        authority="business-blueprint-v2.experience.public",
        ui_location="business-identity?tab=brand-assets",
        missing_input="Governed public template",
        why="Pages and Studio need a declared presentation contract before publication.",
        verify="Reload Theme Style and confirm the selected public template reference.",
    )
    check(
        "seo",
        "SEO defaults",
        _present(seo.get("defaultLocale")) or _present(localization.get("defaultLanguage")),
        importance="recommended",
        authority="business-blueprint-v2.seo",
        ui_location="system-access?tab=permalink",
        missing_input="Default SEO locale and URL policy",
        why="Search metadata and generated URLs need stable business defaults.",
        verify="Open Permalink and SEO, then confirm the locale and URL preview are stable.",
    )

    enabled_integrations = [
        value for value in integrations.values() if isinstance(value, dict) and value.get("enabled") is True
    ]
    configured_integrations = [value for value in enabled_integrations if _present(value.get("provider"))]
    integration_ready = bool(enabled_integrations) and len(configured_integrations) == len(enabled_integrations)
    check(
        "integrations",
        "Enabled integrations",
        integration_ready,
        importance="optional",
        authority="business-blueprint-v2.integrations",
        ui_location="system-access?tab=notifications",
        missing_input="Provider selection for each enabled integration",
        why="Enabled connections must identify their provider before runtime health can be verified.",
        verify="Open the relevant connection screen and run its non-destructive connection check.",
    )

    required = [item for item in checks if item["importance"] == "required"]
    required_ready = sum(item["status"] == "ready" for item in required)
    recommended = [item for item in checks if item["importance"] == "recommended"]
    recommended_ready = sum(item["status"] == "ready" for item in recommended)
    blockers = [item for item in required if item["status"] != "ready"]
    attention = [item for item in checks if item["status"] != "ready"]
    metadata = source.get("metadata") if isinstance(source.get("metadata"), dict) else {}

    stable = {
        "contractVersion": CONTRACT_VERSION,
        "projectionStatus": "DERIVED_READ_ONLY_NOT_RUNTIME_CERTIFICATION",
        "business": {"slug": tenant_slug, "displayName": display_name},
        "authority": {
            "configuration": "business-blueprint-v2",
            "domains": "control-plane.tenant-website-domains",
            "tenantScope": "authenticated-selected-business",
        },
        "blueprintVersion": metadata.get("blueprintVersion"),
        "status": "ready" if not blockers else "blocked",
        "requiredReady": required_ready,
        "requiredTotal": len(required),
        "recommendedReady": recommended_ready,
        "recommendedTotal": len(recommended),
        "checks": checks,
        "blockers": blockers,
        "attention": attention,
        "invariants": [
            "The authenticated server session selects the business.",
            "No database name, credential reference or secret value is returned.",
            "Configuration readiness does not certify a live website or provider connection.",
        ],
    }
    return {**stable, "fingerprint": _fingerprint(stable)}
