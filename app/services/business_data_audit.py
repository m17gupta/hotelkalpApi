"""Read-only completeness audit for an existing Kalp business."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    AuditEventModel,
    KnowledgeDocumentModel,
    OutboxEventModel,
    ScopeInvitationModel,
    ScopeMembershipModel,
    ScopeMembershipRoleModel,
    UserModel,
    UserRoleAssignmentModel,
)
from app.db.mongo import get_runtime_mongo_database
from app.repositories import platform as platform_repository
from app.services.errors import NotFoundError
from app.services.vertical_sample_data import domain_inventory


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


def _count(collection) -> int:
    try:
        return int(collection.count_documents({}))
    except Exception:
        return len(list(collection.find({})))


def audit_business_data(
    db: Session,
    settings: Settings,
    *,
    tenant_slug: str,
) -> dict[str, Any]:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_slug}' was not found.")
    agency = platform_repository.get_agency_by_id(db, tenant.agency_id)
    runtime = get_runtime_mongo_database(settings, database_name=tenant.mongo_db_name)
    collection_names = set(runtime.list_collection_names())

    blueprint = runtime["business_blueprints_v2"].find_one(
        {"tenant.id": str(tenant.id)}
    ) or {}
    workspace = runtime["website_workspace_state"].find_one(
        {"documentKey": "website-workspace"}
    ) or {}
    knowledge_key = f"business.{tenant.slug}.onboarding-profile"
    knowledge = db.scalar(
        select(KnowledgeDocumentModel).where(
            KnowledgeDocumentModel.document_key == knowledge_key
        )
    )
    tenant_invitation = db.scalar(
        select(ScopeInvitationModel).where(
            ScopeInvitationModel.scope_type == "tenant",
            ScopeInvitationModel.scope_id == str(tenant.id),
        )
    )
    membership = db.scalar(
        select(ScopeMembershipModel).where(
            ScopeMembershipModel.scope_type == "tenant",
            ScopeMembershipModel.scope_id == str(tenant.id),
            ScopeMembershipModel.status == "active",
        )
    )
    membership_role = (
        db.scalar(
            select(ScopeMembershipRoleModel).where(
                ScopeMembershipRoleModel.membership_id == membership.id,
                ScopeMembershipRoleModel.status == "active",
            )
        )
        if membership
        else None
    )
    users = list(
        db.scalars(
            select(UserModel).where(UserModel.tenant_id == str(tenant.id))
        ).all()
    )
    user_ids = [str(user.id) for user in users]
    role_assignments = (
        list(
            db.scalars(
                select(UserRoleAssignmentModel).where(
                    UserRoleAssignmentModel.user_id.in_(user_ids)
                )
            ).all()
        )
        if user_ids
        else []
    )
    audit_event = db.scalar(
        select(AuditEventModel).where(
            AuditEventModel.tenant_id == str(tenant.id),
            AuditEventModel.action == "platform.tenant.created",
        )
    )
    outbox_event = db.scalar(
        select(OutboxEventModel).where(
            OutboxEventModel.tenant_id == str(tenant.id),
            OutboxEventModel.event_name == "tenant.provisioned",
        )
    )
    deployment = platform_repository.get_tenant_website_deployment(
        db, tenant_id=str(tenant.id)
    )
    domains = platform_repository.list_tenant_website_domains(
        db, tenant_id=str(tenant.id)
    )

    criteria: list[dict[str, Any]] = []

    def check(
        key: str,
        category: str,
        label: str,
        weight: int,
        passed: bool,
        *,
        target: str,
        detail: str,
        hint: str,
    ) -> None:
        criteria.append(
            {
                "key": key,
                "category": category,
                "label": label,
                "weight": weight,
                "earned": weight if passed else 0,
                "status": "complete" if passed else "missing",
                "target": target,
                "detail": detail,
                "hint": None if passed else hint,
            }
        )

    check(
        "control.tenant",
        "Control plane",
        "Tenant identity",
        4,
        all(_present(item) for item in [tenant.id, tenant.slug, tenant.display_name]),
        target="PostgreSQL: tenants",
        detail=f"{tenant.display_name} ({tenant.slug})",
        hint="Fill the tenant display name and immutable slug.",
    )
    check(
        "control.agency",
        "Control plane",
        "Agency ownership",
        3,
        agency is not None,
        target="PostgreSQL: agencies / tenants.agency_id",
        detail=agency.name if agency else "Agency link is missing",
        hint="Associate the tenant with a valid agency record.",
    )
    check(
        "control.admin",
        "Control plane",
        "Owner administration",
        3,
        _present(tenant.admin_email),
        target="PostgreSQL: tenants.admin_email",
        detail=tenant.admin_email or "No owner Admin email",
        hint="Add the verified business owner/Admin email.",
    )
    check(
        "control.users",
        "Control plane",
        "Business users",
        3,
        bool(users),
        target="PostgreSQL: users.tenant_id",
        detail=f"{len(users)} tenant-scoped user(s)",
        hint="Create or associate at least one verified business user.",
    )
    check(
        "control.vertical",
        "Control plane",
        "Vertical and business type",
        3,
        _present(tenant.vertical_packs) and _present(tenant.business_type),
        target="PostgreSQL: tenants.vertical_packs, tenants.business_type",
        detail=f"{tenant.vertical_packs or 'none'} / {tenant.business_type or 'none'}",
        hint="Select the governed vertical and a specific business type.",
    )
    check(
        "control.runtime",
        "Control plane",
        "Runtime database assignment",
        4,
        _present(tenant.mongo_db_name) and bool(collection_names),
        target="PostgreSQL: tenants.mongo_db_name; MongoDB: tenant database",
        detail=f"{tenant.mongo_db_name or 'unassigned'} ({len(collection_names)} collections)",
        hint="Assign or repair the tenant runtime database and run workspace synchronization.",
    )

    check(
        "blueprint.v2",
        "Blueprint",
        "Blueprint V2",
        5,
        bool(blueprint),
        target="MongoDB: business_blueprints_v2",
        detail="Blueprint found" if blueprint else "Blueprint missing",
        hint="Seed or migrate the tenant to Blueprint V2.",
    )
    check(
        "blueprint.business",
        "Blueprint",
        "Business identity",
        4,
        _present(_path(blueprint, "business", "name"))
        and _present(_path(blueprint, "business", "industry")),
        target="MongoDB: business_blueprints_v2.business",
        detail=f"{_path(blueprint, 'business', 'name') or 'name missing'} / {_path(blueprint, 'business', 'industry') or 'industry missing'}",
        hint="Fill business.name and business.industry in the Blueprint.",
    )
    check(
        "blueprint.contact",
        "Blueprint",
        "Business contact",
        4,
        _present(
            _path(
                blueprint,
                "business",
                "contact",
                "communications",
                "primaryEmail",
            )
        )
        and _present(
            _path(
                blueprint,
                "business",
                "contact",
                "contactInfo",
                "primaryPhone",
            )
        ),
        target="MongoDB: business_blueprints_v2.business.contact",
        detail="Primary email and phone checked",
        hint="Add the primary business email and phone number.",
    )
    check(
        "blueprint.localization",
        "Blueprint",
        "Localization",
        4,
        _present(_path(blueprint, "localization", "defaultLanguage"))
        and _present(_path(blueprint, "localization", "defaultCurrency")),
        target="MongoDB: business_blueprints_v2.localization",
        detail=f"{_path(blueprint, 'localization', 'defaultLanguage') or 'language missing'} / {_path(blueprint, 'localization', 'defaultCurrency') or 'currency missing'}",
        hint="Set default language, active languages and default currency.",
    )
    check(
        "blueprint.capabilities",
        "Blueprint",
        "Capabilities",
        4,
        _present(_path(blueprint, "platform", "features")),
        target="MongoDB: business_blueprints_v2.platform.features",
        detail=f"{len(_path(blueprint, 'platform', 'features') or {})} feature flags",
        hint="Map selected onboarding features to governed capability codes.",
    )
    check(
        "blueprint.experience",
        "Blueprint",
        "Public experience",
        4,
        _present(_path(blueprint, "experience", "public", "templateRef")),
        target="MongoDB: business_blueprints_v2.experience.public",
        detail=_path(blueprint, "experience", "public", "templateRef")
        or "Template missing",
        hint="Assign a governed public template and navigation profile.",
    )

    page_count = _count(runtime["site_pages"])
    section_count = _count(runtime["studio_section_registry"])
    category_count = _count(runtime["commerce_categories"])
    attribute_count = _count(runtime["commerce_attribute_definitions"])
    check(
        "website.workspace",
        "Website workspace",
        "Workspace state",
        4,
        workspace.get("status") == "ready",
        target="MongoDB: website_workspace_state",
        detail=workspace.get("status") or "State missing",
        hint="Run the website workspace synchronization/repair action.",
    )
    check(
        "website.pages",
        "Website workspace",
        "Pages",
        4,
        page_count >= 4,
        target="MongoDB: site_pages",
        detail=f"{page_count} pages",
        hint="Create at least Home, About, Contact and the primary vertical page.",
    )
    check(
        "website.sections",
        "Website workspace",
        "Section registry",
        3,
        section_count >= 5,
        target="MongoDB: studio_section_registry",
        detail=f"{section_count} reusable sections",
        hint="Initialize the governed Studio section registry.",
    )
    check(
        "website.navigation",
        "Website workspace",
        "Primary navigation",
        3,
        _count(runtime["cms_menus"]) >= 1,
        target="MongoDB: cms_menus",
        detail=f"{_count(runtime['cms_menus'])} menus",
        hint="Create an active primary navigation menu.",
    )
    check(
        "website.header",
        "Website workspace",
        "Header",
        2,
        _count(runtime["cms_header"]) >= 1,
        target="MongoDB: cms_header",
        detail=f"{_count(runtime['cms_header'])} headers",
        hint="Create an editable header and connect its primary navigation.",
    )
    check(
        "website.footer",
        "Website workspace",
        "Footer",
        2,
        _count(runtime["cms_footer"]) >= 1,
        target="MongoDB: cms_footer",
        detail=f"{_count(runtime['cms_footer'])} footers",
        hint="Create an editable footer with business contact and policy links.",
    )
    check(
        "website.taxonomy",
        "Website workspace",
        "Categories and attributes",
        3,
        category_count > 0 and attribute_count > 0,
        target="MongoDB: commerce_categories, commerce_attribute_definitions",
        detail=f"{category_count} categories / {attribute_count} attributes",
        hint="Add meaningful categories and vertical-specific attributes.",
    )
    check(
        "website.knowledge",
        "Website workspace",
        "Onboarding Knowledge profile",
        4,
        knowledge is not None,
        target="PostgreSQL: knowledge_documents; MongoDB: knowledge_document_bodies",
        detail=knowledge_key,
        hint="Regenerate the business onboarding Knowledge profile.",
    )

    check(
        "operations.audit",
        "Operations",
        "Creation audit",
        2,
        audit_event is not None,
        target="PostgreSQL: audit_events",
        detail="Tenant creation evidence found" if audit_event else "Evidence missing",
        hint="Backfill a governed tenant-creation audit event.",
    )
    check(
        "operations.outbox",
        "Operations",
        "Provisioning event",
        2,
        outbox_event is not None,
        target="PostgreSQL: outbox_events",
        detail="tenant.provisioned found" if outbox_event else "Event missing",
        hint="Repair or replay the tenant.provisioned outbox event.",
    )
    check(
        "operations.owner",
        "Operations",
        "Owner access",
        4,
        membership is not None and membership_role is not None,
        target="PostgreSQL: scope_invitations, scope_memberships, scope_membership_roles",
        detail=(
            f"Active {membership_role.role_name}"
            if membership_role
            else f"Invitation {tenant_invitation.status}"
            if tenant_invitation
            else "No invitation or membership"
        ),
        hint="Deliver/accept the owner invitation and activate tenant_admin membership.",
    )
    check(
        "operations.permissions",
        "Operations",
        "User role assignments",
        4,
        bool(role_assignments),
        target="PostgreSQL: user_role_assignment, roles_list, role_permissions_list",
        detail=f"{len(role_assignments)} explicit role assignment(s)",
        hint="Assign a governed tenant role to each business user and verify its vertical permission bundle.",
    )
    check(
        "operations.deployment",
        "Operations",
        "Website deployment record",
        3,
        deployment is not None,
        target="PostgreSQL: tenant_website_deployments",
        detail=deployment.status if deployment else "Not started",
        hint="Create a deployment record when the business is ready to publish.",
    )

    vertical = str(tenant.vertical_packs or "").lower()
    if "commerce" in vertical or "ecommerce" in vertical:
        content_collection = "commerce_products"
        content_label = "Products"
        content_hint = "Add or import at least one complete product with price and inventory."
    elif "hotel" in vertical:
        content_collection = "hotel_properties"
        content_label = "Property profile"
        content_hint = "Fill the property profile, rooms, rates and availability."
    else:
        content_collection = "discovery_profiles"
        content_label = "Business discovery content"
        content_hint = "Fill services, business summary and primary conversion content."
    content_count = _count(runtime[content_collection])
    check(
        "vertical.content",
        "Vertical data",
        content_label,
        10,
        content_count > 0,
        target=f"MongoDB: {content_collection}",
        detail=f"{content_count} records",
        hint=content_hint,
    )
    check(
        "vertical.brand",
        "Vertical data",
        "Brand identity",
        5,
        _present(_path(blueprint, "business", "brand", "tagline"))
        and _present(_path(blueprint, "business", "brand", "logoRef")),
        target="MongoDB: business_blueprints_v2.business.brand",
        detail="Tagline and logo reference checked",
        hint="Add the approved tagline and upload/confirm the primary logo.",
    )

    score = sum(item["earned"] for item in criteria)
    max_score = sum(item["weight"] for item in criteria)
    percentage = round((score / max_score) * 100) if max_score else 0
    missing = [item for item in criteria if item["status"] == "missing"]
    categories: list[dict[str, Any]] = []
    for category in dict.fromkeys(item["category"] for item in criteria):
        items = [item for item in criteria if item["category"] == category]
        possible = sum(item["weight"] for item in items)
        earned = sum(item["earned"] for item in items)
        categories.append(
            {
                "category": category,
                "score": earned,
                "maxScore": possible,
                "percentage": round((earned / possible) * 100) if possible else 0,
            }
        )

    return {
        "schemaVersion": "1.1.0",
        "tenant": {
            "id": str(tenant.id),
            "slug": tenant.slug,
            "displayName": tenant.display_name,
            "database": tenant.mongo_db_name,
            "vertical": tenant.vertical_packs,
        },
        "score": score,
        "maxScore": max_score,
        "percentage": percentage,
        "grade": (
            "excellent"
            if percentage >= 90
            else "healthy"
            if percentage >= 75
            else "needs_attention"
            if percentage >= 60
            else "incomplete"
        ),
        "summary": {
            "complete": len(criteria) - len(missing),
            "missing": len(missing),
            "total": len(criteria),
        },
        "categories": categories,
        "checks": criteria,
        "missing": missing,
        "optional": {
            "domainCount": len(domains),
            "deploymentStatus": deployment.status if deployment else "not_started",
            "publicationReady": bool(
                deployment and deployment.status in {"ready", "deployed"}
            ),
        },
        "domains": domain_inventory(db, settings, tenant_slug=tenant_slug),
        "readOnly": True,
    }
