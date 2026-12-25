from __future__ import annotations

from typing import Any

from app.core.authz import PERMISSION_REGISTRY
from app.schemas.vertical_definition import VerticalDefinitionDraft
from app.services.capabilities import CAPABILITY_CATALOG
from app.services.ecosystem_contract import (
    ai_adaptability_policy,
    algorithmic_decision_policy,
    autofill_policy,
    decision_routing_policy,
)
from app.services.vertical_definitions import (
    build_adapt_context,
    definition_checksum,
    evaluate_vertical_readiness,
)


_INFRASTRUCTURE = ["postgresql", "mongodb", "redis", "website_automation"]


def _element(
    kind: str,
    key: str,
    *,
    depends_on: list[str] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "key": key,
        "version": "1.0.0-candidate.1",
        "dependsOn": depends_on or [],
        "config": config or {},
    }


def _definition(
    *,
    key: str,
    aliases: list[str],
    label: str,
    purpose: str,
    admin_archetype: str,
    onboarding_eligible: bool,
    elements: list[dict[str, Any]],
    evidence_requirements: list[str],
    pilot_tenant_slug: str | None = None,
    requires_verticals: list[str] | None = None,
) -> VerticalDefinitionDraft:
    return VerticalDefinitionDraft.model_validate({
        "schemaVersion": "1.0.0",
        "key": key,
        "aliases": aliases,
        "label": label,
        "purpose": purpose,
        "isolationPolicy": "tenant_database",
        "adminArchetype": admin_archetype,
        "onboardingEligible": onboarding_eligible,
        "infrastructureRequirements": list(_INFRASTRUCTURE),
        "elements": elements,
        "adapt": {
            "profileKey": f"vertical.{key}",
            "pilotTenantSlug": pilot_tenant_slug,
            "evidenceRequirements": evidence_requirements,
            "rollbackPlanRef": f"docs://verticals/{key}/rollback-v1",
        },
        "metadata": {
            "builtInCandidate": True,
            "candidateVersion": "1.0.0-candidate.1",
            "requiresVerticals": requires_verticals or [],
            "activationPolicy": "EXPLICIT_IMPORT_AND_LIFECYCLE_PROMOTION_REQUIRED",
        },
    })


def _portfolio() -> VerticalDefinitionDraft:
    return _definition(
        key="portfolio",
        aliases=["cms", "website", "general"],
        label="Portfolio",
        purpose="Provide the default business presence profile while CMS remains a shared module available to every vertical.",
        admin_archetype="studio_plus_storefront",
        onboarding_eligible=True,
        elements=[
            _element("module", "cms.workspace", config={"adminModuleKey": "cms"}),
            _element("capability", "cms.content", depends_on=["module:cms.workspace", "data_domain:cms.content"]),
            _element("capability", "cms.forms", depends_on=["module:cms.workspace", "data_domain:cms.forms"]),
            _element("capability", "cms.seo", depends_on=["module:cms.workspace"]),
            _element("data_domain", "cms.content", config={"authority": "mongodb", "samplePack": "cms"}),
            _element("data_domain", "cms.forms", config={"authority": "mongodb"}),
            _element("data_domain", "business.profile", config={"authority": "mongodb", "samplePack": "business"}),
            _element("permission", "publishing.pages.read"),
            _element("permission", "publishing.pages.manage"),
            _element("permission", "forms.read"),
            _element("permission", "forms.manage"),
            _element("template", "kalp-cms-v1", config={"templateKey": "kalp-cms-v1"}),
            _element("adapt_profile", "vertical.portfolio", config={"rulesetKey": "vertical.portfolio"}),
        ],
        evidence_requirements=[
            "tenant isolation for pages, content types, media and forms",
            "Admin, Studio and public revision parity",
            "header, footer and menu release bindings",
            "mobile and SEO runtime evidence",
        ],
    )


def _commerce() -> VerticalDefinitionDraft:
    return _definition(
        key="commerce",
        aliases=["ecommerce", "e-commerce"],
        label="Commerce",
        purpose="Operate catalog, inventory, customers, checkout, orders, finance and fulfilment for a tenant storefront.",
        admin_archetype="admin_plus_storefront",
        onboarding_eligible=True,
        pilot_tenant_slug="nestcraft",
        elements=[
            _element("module", "commerce.catalog", config={"adminModuleKey": "catalog"}),
            _element("module", "commerce.inventory"),
            _element("module", "commerce.orders", config={"adminModuleKey": "ecommerce"}),
            _element("module", "commerce.fulfillment"),
            _element("module", "commerce.finance"),
            _element("capability", "commerce.catalog", depends_on=["module:commerce.catalog", "data_domain:commerce.catalog"]),
            _element("capability", "commerce.inventory", depends_on=["module:commerce.inventory", "data_domain:commerce.inventory"]),
            _element("capability", "commerce.checkout", depends_on=["module:commerce.orders", "data_domain:commerce.orders", "capability:commerce.inventory"]),
            _element("capability", "commerce.fulfillment", depends_on=["module:commerce.fulfillment", "data_domain:commerce.fulfillment"]),
            _element("capability", "commerce.finance", depends_on=["module:commerce.finance", "data_domain:commerce.finance"]),
            _element("data_domain", "commerce.catalog", config={"authority": "mongodb", "samplePack": "commerce"}),
            _element("data_domain", "commerce.inventory", config={"authority": "mongodb"}),
            _element("data_domain", "commerce.orders", config={"authority": "mongodb"}),
            _element("data_domain", "commerce.customers", config={"authority": "postgresql"}),
            _element("data_domain", "commerce.fulfillment", config={"authority": "mongodb"}),
            _element("data_domain", "commerce.finance", config={"authority": "mongodb"}),
            *[_element("permission", permission) for permission in (
                "commerce.catalog.read", "commerce.catalog.manage",
                "commerce.inventory.read", "commerce.inventory.manage",
                "commerce.orders.read", "commerce.orders.manage",
                "commerce.customers.read", "commerce.customers.manage",
                "commerce.fulfillment.read", "commerce.fulfillment.manage",
                "commerce.finance.read", "commerce.finance.manage",
            )],
            _element("template", "kalp-ecommerce-v2", config={"templateKey": "kalp-ecommerce-v2"}),
            _element("adapt_profile", "vertical.commerce", config={"rulesetKey": "vertical.commerce"}),
        ],
        evidence_requirements=[
            "Nestcraft tenant isolation and approved storefront projection",
            "customer to order to payment to invoice to fulfilment correlation",
            "catalog, warehouse, supplier, migration and review Admin visibility",
            "rollback without inventory, payment or publication corruption",
        ],
    )


def _hotel() -> VerticalDefinitionDraft:
    return _definition(
        key="hotel",
        aliases=["hospitality"],
        label="Hotel and hospitality",
        purpose="Operate hotel properties, rooms, reservations, stays, staff, housekeeping, maintenance and folio finance.",
        admin_archetype="admin_plus_storefront",
        onboarding_eligible=True,
        elements=[
            *[_element("module", module) for module in (
                "hotel.properties", "hotel.inventory", "hotel.reservations", "hotel.operations"
            )],
            _element("capability", "hotel.property-management", depends_on=["module:hotel.properties", "data_domain:hotel.properties"]),
            _element("capability", "hotel.inventory", depends_on=["module:hotel.inventory", "data_domain:hotel.inventory"]),
            _element("capability", "hotel.reservations", depends_on=["module:hotel.reservations", "data_domain:hotel.reservations"]),
            _element("capability", "hotel.operations", depends_on=["module:hotel.operations", "data_domain:hotel.operations"]),
            _element("capability", "hotel.finance", depends_on=["module:hotel.operations", "data_domain:hotel.finance"]),
            _element("data_domain", "hotel.properties", config={"authority": "mongodb", "samplePack": "hotel"}),
            _element("data_domain", "hotel.inventory", config={"authority": "mongodb"}),
            _element("data_domain", "hotel.reservations", config={"authority": "mongodb"}),
            _element("data_domain", "hotel.operations", config={"authority": "mongodb"}),
            _element("data_domain", "hotel.finance", config={"authority": "mongodb"}),
            *[_element("permission", permission) for permission in (
                "hotel.properties.read", "hotel.properties.manage",
                "hotel.rooms.read", "hotel.rooms.manage",
                "hotel.reservations.read", "hotel.reservations.manage",
                "hotel.staff.read", "hotel.staff.manage",
                "hotel.operations.read", "hotel.operations.manage",
                "hotel.finance.read", "hotel.finance.manage",
            )],
            _element("adapt_profile", "vertical.hotel", config={"rulesetKey": "vertical.hotel"}),
        ],
        evidence_requirements=[
            "property, room, reservation and guest tenant isolation",
            "reservation to stay to folio to payment to invoice correlation",
            "staff and operations role enforcement",
            "compatible storefront template and rollback evidence",
        ],
    )


def _travel() -> VerticalDefinitionDraft:
    return _definition(
        key="travel",
        aliases=["tourism"],
        label="Travel",
        purpose="Operate travel packages, itineraries, departures, customers, leads, activities, transfers and bookings.",
        admin_archetype="admin_plus_storefront",
        onboarding_eligible=True,
        elements=[
            _element("module", "travel.packages"),
            _element("module", "travel.leads"),
            _element("capability", "travel.packages", depends_on=["module:travel.packages", "data_domain:travel.packages"]),
            _element("capability", "travel.departures", depends_on=["module:travel.packages", "data_domain:travel.departures"]),
            _element("capability", "travel.lead-management", depends_on=["module:travel.leads", "data_domain:travel.leads"]),
            _element("data_domain", "travel.packages", config={"authority": "mongodb", "samplePack": "travel"}),
            _element("data_domain", "travel.departures", config={"authority": "mongodb"}),
            _element("data_domain", "travel.leads", config={"authority": "mongodb"}),
            _element("data_domain", "travel.customers", config={"authority": "mongodb"}),
            _element("data_domain", "travel.bookings", config={"authority": "mongodb"}),
            _element("data_domain", "travel.invoices", config={"authority": "mongodb"}),
            *[_element("permission", permission) for permission in (
                "travel.packages.read", "travel.packages.manage",
                "travel.leads.read", "travel.leads.manage",
                "travel.customers.read", "travel.customers.manage",
                "travel.bookings.read", "travel.bookings.manage",
                "travel.finance.read", "travel.finance.manage",
            )],
            _element("adapt_profile", "vertical.travel", config={"rulesetKey": "vertical.travel"}),
        ],
        evidence_requirements=[
            "package, departure, customer and lead tenant isolation",
            "lead to quote to booking lifecycle evidence",
            "role enforcement and reconciliation evidence",
            "compatible storefront template and rollback evidence",
        ],
    )


def _rental() -> VerticalDefinitionDraft:
    return _definition(
        key="rental",
        aliases=["vehicle-rental", "car-rental"],
        label="Rental",
        purpose="Operate returnable assets with time-based availability, deterministic pricing, bookings, handover, returns and settlement.",
        admin_archetype="admin_only",
        onboarding_eligible=True,
        elements=[
            *[_element("module", module) for module in (
                "rental.fleet", "rental.availability", "rental.bookings",
                "rental.operations", "rental.finance", "rental.analytics",
            )],
            _element("capability", "rental.fleet", depends_on=["module:rental.fleet", "data_domain:rental.fleet"]),
            _element("capability", "rental.availability", depends_on=["module:rental.availability", "data_domain:rental.availability"]),
            _element("capability", "rental.bookings", depends_on=["module:rental.bookings", "data_domain:rental.bookings", "capability:rental.availability"]),
            _element("capability", "rental.operations", depends_on=["module:rental.operations", "data_domain:rental.operations"]),
            _element("capability", "rental.finance", depends_on=["module:rental.finance", "data_domain:rental.finance"]),
            _element("capability", "rental.analytics", depends_on=["module:rental.analytics"]),
            _element("data_domain", "rental.fleet", config={"authority": "mongodb"}),
            _element("data_domain", "rental.availability", config={"authority": "mongodb"}),
            _element("data_domain", "rental.bookings", config={"authority": "mongodb"}),
            _element("data_domain", "rental.operations", config={"authority": "mongodb"}),
            _element("data_domain", "rental.finance", config={"authority": "mongodb"}),
            *[_element("permission", permission) for permission in (
                "rental.fleet.read", "rental.fleet.manage",
                "rental.availability.read", "rental.availability.manage",
                "rental.bookings.read", "rental.bookings.manage",
                "rental.operations.read", "rental.operations.manage",
                "rental.finance.read", "rental.finance.manage",
                "rental.analytics.read",
            )],
            _element("adapt_profile", "vertical.rental", config={"rulesetKey": "vertical.rental"}),
        ],
        evidence_requirements=[
            "vehicle, quote and booking tenant isolation",
            "availability conflict and deterministic pricing evidence",
            "booking to handover to return to settlement lifecycle evidence",
            "role enforcement, uncertain-write reconciliation and rollback evidence",
        ],
    )


def _clinic() -> VerticalDefinitionDraft:
    return _definition(
        key="clinic",
        aliases=["hospital", "healthcare", "medical"],
        label="Clinic / Hospital",
        purpose="Operate outpatient/inpatient appointments, patient clinical history, diagnostic lab tests, pharmacy medicines, and hospital management.",
        admin_archetype="admin_only",
        onboarding_eligible=True,
        elements=[
            *[_element("module", module) for module in (
                "clinic.appointments", "clinic.patients", "clinic.tests",
                "clinic.medicines", "clinic.management",
            )],
            *[_element("data_domain", domain, config={"authority": "mongodb"}) for domain in (
                "clinic.appointments", "clinic.patients", "clinic.tests",
                "clinic.medicines", "clinic.management",
            )],
            *[_element("permission", p) for p in (
                "clinic.appointments.read", "clinic.appointments.manage",
                "clinic.patients.read", "clinic.patients.manage",
                "clinic.tests.read", "clinic.tests.manage",
                "clinic.medicines.read", "clinic.medicines.manage",
                "clinic.management.read", "clinic.management.manage",
            )],
        ],
        evidence_requirements=[
            "patient and clinical record tenant isolation",
            "appointment queue transitions and optimistic revisioning",
            "atomic medicine dispensing inventory guard",
        ],
    )


def built_in_vertical_definitions() -> tuple[VerticalDefinitionDraft, ...]:
    return (_portfolio(), _commerce(), _hotel(), _travel(), _rental(), _clinic())


def _check(
    key: str,
    actual: Any,
    expected: Any,
    detail: str,
) -> dict[str, Any]:
    status = "missing_authority" if expected is None else (
        "match" if actual == expected else "drift"
    )
    return {
        "key": key,
        "status": status,
        "actual": actual,
        "expected": expected,
        "detail": detail,
    }


def built_in_vertical_candidate_catalog() -> dict[str, Any]:
    # Imports stay local so the read-only calibration layer cannot become a
    # dependency of the runtime registries it is comparing.
    from app.services.blueprint_modules import PROFILES
    from app.services.platform import ONBOARDING_VERTICALS, VERTICAL_MODULES
    from app.services.site_templates import SITE_TEMPLATE_CATALOG
    from app.services.vertical_sample_data import compatible_packs

    template_by_vertical = {
        "commerce" if item["vertical"] == "ecommerce" else item["vertical"]: item["key"]
        for item in SITE_TEMPLATE_CATALOG
    }
    capability_codes = {item["code"] for item in CAPABILITY_CATALOG}
    items: list[dict[str, Any]] = []
    for definition in built_in_vertical_definitions():
        by_kind: dict[str, list[Any]] = {}
        for element in definition.elements:
            by_kind.setdefault(element.kind, []).append(element)
        modules = sorted(item.key for item in by_kind.get("module", []))
        capabilities = sorted(item.key for item in by_kind.get("capability", []))
        permissions = sorted(item.key for item in by_kind.get("permission", []))
        templates = sorted(
            str(item.config["templateKey"])
            for item in by_kind.get("template", [])
            if item.config.get("templateKey")
        )
        own_sample_packs = sorted({
            str(item.config["samplePack"])
            for item in by_kind.get("data_domain", [])
            if item.config.get("samplePack")
        })
        composed_sample_packs = list(own_sample_packs)
        if "cms" in definition.metadata.get("requiresVerticals", []):
            composed_sample_packs = sorted({"cms", "business", *own_sample_packs})
        profile_key = "commerce" if definition.key == "commerce" else definition.key
        profile = PROFILES.get(profile_key)
        admin_modules = sorted({
            str(item.config["adminModuleKey"])
            for item in by_kind.get("module", [])
            if item.config.get("adminModuleKey")
        })
        checks = [
            _check(
                "legacy_modules",
                modules,
                sorted(VERTICAL_MODULES.get(definition.key, [])),
                "Canonical business modules should reconcile with the current code registry.",
            ),
            _check(
                "onboarding_eligibility",
                definition.onboardingEligible,
                definition.key in ONBOARDING_VERTICALS,
                "Candidate eligibility must not silently change current onboarding availability.",
            ),
            _check(
                "admin_modules",
                admin_modules,
                sorted(profile["modules"]) if profile else None,
                "Admin module bindings are projections, not business module identities.",
            ),
            _check(
                "template",
                templates[0] if templates else None,
                template_by_vertical.get(definition.key),
                "A missing template is a blocker, not an inferred CMS/ecommerce fallback.",
            ),
            _check(
                "sample_data_packs",
                composed_sample_packs,
                sorted(compatible_packs(definition.key)),
                "Composed sample packs must match the current non-production calibration surface.",
            ),
            _check(
                "capability_catalog_coverage",
                sorted(item for item in capabilities if item in capability_codes),
                capabilities,
                "Every Vertical capability should eventually resolve to the shared capability registry.",
            ),
            _check(
                "permission_registry",
                sorted(item for item in permissions if item in PERMISSION_REGISTRY),
                permissions,
                "Every permission must resolve to the canonical server registry.",
            ),
        ]
        definition_json = definition.model_dump(mode="json")
        items.append({
            "key": definition.key,
            "status": "matched" if all(item["status"] == "match" for item in checks) else "calibration_required",
            "candidateChecksum": definition_checksum(definition_json),
            "definition": definition_json,
            "readiness": evaluate_vertical_readiness(definition),
            "adaptContext": build_adapt_context(definition),
            "calibration": {
                "checks": checks,
                "matched": sum(item["status"] == "match" for item in checks),
                "total": len(checks),
                "activationAllowed": False,
                "mutationAllowed": False,
            },
        })
    return {
        "contractVersion": "1.0.0",
        "artifactStatus": "READ_ONLY_BUILT_IN_CANDIDATES",
        "authority": "BUSINESS_CORE",
        "aiAdaptability": ai_adaptability_policy(),
        "autofill": autofill_policy(),
        "decisionRouting": decision_routing_policy(),
        "algorithmicDecisions": algorithmic_decision_policy(),
        "items": items,
        "invariants": [
            "Candidates are not persisted Vertical Definitions.",
            "Candidates do not alter onboarding, tenant modules, permissions, templates or sample data.",
            "Commerce uses Nestcraft for evidence only and contains no Nestcraft-specific capability code.",
            "Import and lifecycle promotion require a separate explicit work order.",
        ],
    }
