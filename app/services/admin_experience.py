from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    AdminExperienceProfileModel,
    AuditEventModel,
    TenantAdminExperienceAssignmentModel,
    TenantModel,
)
from app.repositories.platform import create_audit_event
from app.services.admin_route_manifest import (
    manifest_pin,
    resolve_sidebar_routes,
    route_manifest_projection,
    validate_sidebar_routes,
)
from app.services.errors import ConflictError, ValidationError
from app.services.platform_configuration import admin_experience_activation_gate


PROJECT_ARCHETYPES: dict[str, dict[str, Any]] = {
    "admin_only": {
        "label": "Admin only",
        "description": "A bounded business operations and data-management console without Studio or storefront.",
        "surfaces": ["admin"],
        "studioModes": ["disabled"],
        "defaultStudioMode": "disabled",
    },
    "admin_plus_storefront": {
        "label": "Admin + managed storefront",
        "description": "A business Admin plus immutable storefront releases without end-user Studio access.",
        "surfaces": ["admin", "storefront"],
        "studioModes": ["disabled", "optional"],
        "defaultStudioMode": "disabled",
    },
    "studio_plus_storefront": {
        "label": "Studio + storefront",
        "description": "A page/section editing workspace with immutable revisions and shared storefront rendering.",
        "surfaces": ["admin", "studio", "storefront"],
        "studioModes": ["required"],
        "defaultStudioMode": "required",
    },
    "service_console": {
        "label": "Service console",
        "description": "An operational console for a bounded service, workflow or integration fleet.",
        "surfaces": ["admin"],
        "studioModes": ["disabled"],
        "defaultStudioMode": "disabled",
    },
    "multi_site_shared_admin": {
        "label": "Multi-site shared Admin",
        "description": "One governed Admin controlling multiple sites or business experiences.",
        "surfaces": ["admin", "storefront"],
        "studioModes": ["disabled", "optional", "required"],
        "defaultStudioMode": "optional",
    },
}

SHELL_TEMPLATES = {"command", "workspace", "compact", "editorial"}
ADMIN_SURFACE_MODES = {"embedded", "dedicated", "selectable"}
_PROFILE_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{2,119}$")

DEFAULT_LAYOUT_CONTRACT = {
    "breadcrumbs": "required",
    "pageTitle": "required",
    "purposeText": "recommended",
    "primaryActionLimit": 1,
    "responsiveViewports": [390, 768, 1440],
    "keyboardNavigation": True,
    "accessibleContrast": True,
    "direction": "language",
}

DEFAULT_THEME_TOKENS = {
    "fontFamily": "Inter",
    "radius": "14px",
    "density": "comfortable",
    "primary": "#6366f1",
    "surface": "#0f172a",
    "accent": "#22d3ee",
}

DEFAULT_ADMIN_ONLY_SIDEBAR = [
    {
        "routeKey": "tenant.dashboard",
        "key": "dashboard",
        "label": "Dashboard",
        "group": "overview",
        "order": 10,
    },
    {
        "routeKey": "tenant.users",
        "key": "users",
        "label": "Users",
        "group": "workspace",
        "order": 20,
    },
    {
        "routeKey": "tenant.settings",
        "key": "settings",
        "label": "Settings",
        "group": "system",
        "order": 90,
    },
]

VERTICAL_RECOMMENDATIONS = [
    {"vertical": "ecommerce", "recommendedArchetype": "admin_plus_storefront", "studioMode": "optional", "primaryDomains": ["catalog", "pricing", "orders", "customers", "fulfillment"]},
    {"vertical": "dzinly", "recommendedArchetype": "multi_site_shared_admin", "studioMode": "optional", "primaryDomains": ["sites", "projects", "properties", "designs", "approvals", "proposals"]},
    {"vertical": "hotel", "recommendedArchetype": "admin_plus_storefront", "studioMode": "optional", "primaryDomains": ["properties", "rooms", "rates", "availability", "reservations"]},
    {"vertical": "travel", "recommendedArchetype": "admin_plus_storefront", "studioMode": "optional", "primaryDomains": ["destinations", "packages", "departures", "bookings", "travellers"]},
    {"vertical": "learning", "recommendedArchetype": "admin_plus_storefront", "studioMode": "optional", "primaryDomains": ["courses", "cohorts", "lessons", "enrolments", "assessments"]},
    {"vertical": "dining", "recommendedArchetype": "admin_plus_storefront", "studioMode": "optional", "primaryDomains": ["venues", "menus", "tables", "reservations", "orders"]},
    {"vertical": "property", "recommendedArchetype": "admin_plus_storefront", "studioMode": "optional", "primaryDomains": ["listings", "units", "agents", "leads", "visits"]},
    {"vertical": "clinic", "recommendedArchetype": "service_console", "studioMode": "disabled", "primaryDomains": ["practitioners", "services", "appointments", "patients", "records"]},
]


def archetype_catalog() -> dict[str, Any]:
    return {
        "contractVersion": "1.0.0",
        "archetypes": [
            {"key": key, **definition}
            for key, definition in PROJECT_ARCHETYPES.items()
        ],
        "shellTemplates": sorted(SHELL_TEMPLATES),
        "adminSurfaceModes": sorted(ADMIN_SURFACE_MODES),
        "layoutContract": DEFAULT_LAYOUT_CONTRACT,
        "verticalRecommendations": VERTICAL_RECOMMENDATIONS,
        "routeManifest": route_manifest_projection(),
    }


def _validate_sidebar(items: list[dict[str, Any]]) -> None:
    if not items:
        raise ValidationError("At least one Admin sidebar item is required.")
    keys: set[str] = set()
    route_keys: set[str] = set()
    for item in items:
        key = str(item.get("key") or "").strip()
        label = str(item.get("label") or "").strip()
        route_key = str(item.get("routeKey") or "").strip()
        if not key or not label or not route_key:
            raise ValidationError(
                "Every sidebar item requires key, label and a code-owned routeKey."
            )
        if item.get("route"):
            raise ValidationError(
                "Sidebar profiles cannot supply literal route paths; select a routeKey."
            )
        if key in keys or route_key in route_keys:
            raise ValidationError(
                "Sidebar item keys and route keys must be unique within a profile."
            )
        keys.add(key)
        route_keys.add(route_key)
    if "dashboard" not in keys:
        raise ValidationError("The Admin sidebar must include a dashboard item.")


def _validate_profile_payload(payload: dict[str, Any]) -> None:
    profile_key = str(payload.get("profileKey") or "")
    if not _PROFILE_KEY_RE.fullmatch(profile_key):
        raise ValidationError("Profile key must be a lowercase identifier of at least three characters.")
    archetype = str(payload.get("archetype") or "")
    definition = PROJECT_ARCHETYPES.get(archetype)
    if definition is None:
        raise ValidationError(f"Unknown project archetype '{archetype}'.")
    studio_mode = str(payload.get("studioMode") or definition["defaultStudioMode"])
    if studio_mode not in definition["studioModes"]:
        raise ValidationError(
            f"Studio mode '{studio_mode}' is incompatible with archetype '{archetype}'."
        )
    if str(payload.get("shellTemplate") or "command") not in SHELL_TEMPLATES:
        raise ValidationError("Unknown Admin shell template.")
    if str(payload.get("adminSurfaceMode") or "embedded") not in ADMIN_SURFACE_MODES:
        raise ValidationError("Unknown Admin surface mode.")
    _validate_sidebar(list(payload.get("sidebarRegistry") or []))


def _serialize_profile(row: AdminExperienceProfileModel) -> dict[str, Any]:
    layout_contract = row.layout_contract_json or {}
    route_validation = validate_sidebar_routes(
        row.sidebar_registry_json or [],
        studio_mode=row.studio_mode,
        capability_flags=row.capability_flags_json or [],
        role_policy=row.role_policy_json or {},
        pinned_manifest=(layout_contract.get("routeManifest") or None),
    )
    return {
        "id": row.id,
        "profileKey": row.profile_key,
        "version": row.version,
        "name": row.name,
        "archetype": row.archetype,
        "vertical": row.vertical,
        "studioMode": row.studio_mode,
        "studioEnabled": row.studio_mode == "required",
        "shellTemplate": row.shell_template,
        "capabilityFlags": row.capability_flags_json or [],
        "themeTokens": row.theme_tokens_json or {},
        "sidebarRegistry": resolve_sidebar_routes(row.sidebar_registry_json or []),
        "sidebarReferences": row.sidebar_registry_json or [],
        "rolePolicy": row.role_policy_json or {},
        "layoutContract": layout_contract,
        "adminSurfaceMode": (layout_contract.get("adminSurface") or {}).get("mode", "embedded"),
        "whiteLabel": layout_contract.get(
            "whiteLabel",
            {"inheritFrontBrand": True, "allowOverrides": True},
        ),
        "routeValidation": route_validation,
        "routeManifest": layout_contract.get("routeManifest") or {},
        "status": row.status,
        "createdBy": row.created_by,
        "createdAt": row.created_at.isoformat(),
        "publishedAt": row.published_at.isoformat() if row.published_at else None,
    }


def list_profiles(db: Session) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(AdminExperienceProfileModel).order_by(
            AdminExperienceProfileModel.profile_key,
            AdminExperienceProfileModel.version.desc(),
        )
    ).all()
    return [_serialize_profile(row) for row in rows]


def create_profile_revision(
    db: Session,
    *,
    payload: dict[str, Any],
    expected_version: int,
    actor_user_id: str,
) -> dict[str, Any]:
    _validate_profile_payload(payload)
    profile_key = str(payload["profileKey"])
    latest_version = int(
        db.scalar(
            select(func.max(AdminExperienceProfileModel.version)).where(
                AdminExperienceProfileModel.profile_key == profile_key
            )
        )
        or 0
    )
    if latest_version != expected_version:
        raise ConflictError(
            f"Admin experience version conflict for '{profile_key}': "
            f"expected {expected_version}, found {latest_version}."
        )
    row = AdminExperienceProfileModel(
        profile_key=profile_key,
        version=latest_version + 1,
        name=str(payload["name"]).strip(),
        archetype=str(payload["archetype"]),
        vertical=str(payload.get("vertical") or "custom"),
        studio_mode=str(payload.get("studioMode") or PROJECT_ARCHETYPES[str(payload["archetype"])]["defaultStudioMode"]),
        shell_template=str(payload.get("shellTemplate") or "command"),
        capability_flags_json=list(payload.get("capabilityFlags") or []),
        theme_tokens_json={**DEFAULT_THEME_TOKENS, **dict(payload.get("themeTokens") or {})},
        sidebar_registry_json=list(payload.get("sidebarRegistry") or []),
        role_policy_json=dict(payload.get("rolePolicy") or {}),
        layout_contract_json={
            **DEFAULT_LAYOUT_CONTRACT,
            **dict(payload.get("layoutContract") or {}),
            "adminSurface": {
                "mode": str(payload.get("adminSurfaceMode") or "embedded"),
                "dedicatedAllowed": str(payload.get("adminSurfaceMode") or "embedded") in {"dedicated", "selectable"},
            },
            "whiteLabel": {
                "inheritFrontBrand": bool((payload.get("whiteLabel") or {}).get("inheritFrontBrand", True)),
                "allowOverrides": bool((payload.get("whiteLabel") or {}).get("allowOverrides", True)),
            },
            "routeManifest": manifest_pin(),
        },
        status="draft",
        created_by=actor_user_id,
    )
    db.add(row)
    db.flush()
    create_audit_event(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        action="admin_experience.profile_revision_created",
        subject_type="admin_experience_profile",
        subject_id=row.id,
        description=f"Created Admin experience profile {profile_key} v{row.version}",
        metadata_json={
            "profileKey": profile_key,
            "version": row.version,
            "archetype": row.archetype,
            "studioMode": row.studio_mode,
            "adminSurfaceMode": (row.layout_contract_json.get("adminSurface") or {}).get("mode", "embedded"),
            "routeManifest": row.layout_contract_json.get("routeManifest"),
        },
    )
    db.commit()
    db.refresh(row)
    return _serialize_profile(row)


def publish_profile(
    db: Session,
    *,
    profile_id: str,
    actor_user_id: str,
) -> dict[str, Any]:
    row = db.get(AdminExperienceProfileModel, profile_id)
    if row is None:
        raise ValidationError("Admin experience profile was not found.")
    if row.status == "published":
        return _serialize_profile(row)
    _validate_profile_payload(
        {
            "profileKey": row.profile_key,
            "archetype": row.archetype,
            "studioMode": row.studio_mode,
            "shellTemplate": row.shell_template,
            "sidebarRegistry": row.sidebar_registry_json,
            "adminSurfaceMode": (row.layout_contract_json.get("adminSurface") or {}).get("mode", "embedded"),
        }
    )
    route_validation = validate_sidebar_routes(
        row.sidebar_registry_json or [],
        studio_mode=row.studio_mode,
        capability_flags=row.capability_flags_json or [],
        role_policy=row.role_policy_json or {},
        pinned_manifest=(row.layout_contract_json.get("routeManifest") or None),
    )
    if not route_validation["valid"]:
        raise ValidationError(
            "Admin Route Manifest validation failed: "
            + " ".join(route_validation["errors"])
        )
    row.status = "published"
    row.published_at = datetime.now(UTC)
    create_audit_event(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        action="admin_experience.profile_published",
        subject_type="admin_experience_profile",
        subject_id=row.id,
        description=f"Published Admin experience profile {row.profile_key} v{row.version}",
        metadata_json={
            "profileKey": row.profile_key,
            "version": row.version,
            "routeManifest": row.layout_contract_json.get("routeManifest"),
        },
    )
    db.commit()
    db.refresh(row)
    return _serialize_profile(row)


def assign_profile(
    db: Session,
    *,
    tenant_id: str,
    profile_id: str,
    actor_user_id: str,
    settings: Settings | None = None,
) -> dict[str, Any]:
    tenant = db.get(TenantModel, tenant_id)
    if tenant is None:
        raise ValidationError("Tenant was not found.")
    profile = db.get(AdminExperienceProfileModel, profile_id)
    if profile is None or profile.status != "published":
        raise ValidationError("Only a published Admin experience profile can be assigned.")
    if settings is not None:
        activation = admin_experience_activation_gate(db, settings)
        if not activation["ready"]:
            blocked_keys = ", ".join(
                item["key"] for item in activation["blockers"]
            )
            raise ValidationError(
                "Platform connections must be activated before tenant assignment: "
                + blocked_keys
            )
    route_validation = validate_sidebar_routes(
        profile.sidebar_registry_json or [],
        studio_mode=profile.studio_mode,
        capability_flags=profile.capability_flags_json or [],
        role_policy=profile.role_policy_json or {},
        pinned_manifest=(profile.layout_contract_json.get("routeManifest") or None),
    )
    if not route_validation["valid"]:
        raise ValidationError("Published profile no longer matches the executable Admin Route Manifest.")
    assignment = db.scalar(
        select(TenantAdminExperienceAssignmentModel).where(
            TenantAdminExperienceAssignmentModel.tenant_id == tenant_id
        )
    )
    previous_profile_id = assignment.profile_id if assignment is not None else None
    if assignment is None:
        assignment = TenantAdminExperienceAssignmentModel(
            tenant_id=tenant_id,
            profile_id=profile_id,
            assigned_by=actor_user_id,
            status="active",
        )
        db.add(assignment)
    else:
        assignment.profile_id = profile_id
        assignment.assigned_by = actor_user_id
        assignment.status = "active"
    create_audit_event(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action="admin_experience.profile_assigned",
        subject_type="admin_experience_profile",
        subject_id=profile.id,
        description=f"Assigned {profile.profile_key} v{profile.version} to {tenant.slug}",
        metadata_json={
            "profileKey": profile.profile_key,
            "version": profile.version,
            "archetype": profile.archetype,
            "studioMode": profile.studio_mode,
            "previousProfileId": previous_profile_id,
            "routeManifest": profile.layout_contract_json.get("routeManifest"),
        },
    )
    db.commit()
    return {
        "tenantId": tenant.id,
        "tenantSlug": tenant.slug,
        "source": "published_assignment",
        "assignmentStatus": assignment.status,
        "profile": _serialize_profile(profile),
    }


def assignment_history(db: Session, *, tenant_id: str) -> list[dict[str, Any]]:
    if db.get(TenantModel, tenant_id) is None:
        raise ValidationError("Tenant was not found.")
    events = db.scalars(
        select(AuditEventModel)
        .where(
            AuditEventModel.tenant_id == tenant_id,
            AuditEventModel.action == "admin_experience.profile_assigned",
        )
        .order_by(AuditEventModel.created_at.desc())
    ).all()
    return [
        {
            "id": event.id,
            "profileId": event.subject_id,
            "previousProfileId": (event.metadata_json or {}).get("previousProfileId"),
            "profileKey": (event.metadata_json or {}).get("profileKey"),
            "version": (event.metadata_json or {}).get("version"),
            "actorUserId": event.actor_user_id,
            "createdAt": event.created_at.isoformat(),
        }
        for event in events
    ]


def rollback_assignment(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    settings: Settings | None = None,
) -> dict[str, Any]:
    assignment = db.scalar(
        select(TenantAdminExperienceAssignmentModel).where(
            TenantAdminExperienceAssignmentModel.tenant_id == tenant_id,
            TenantAdminExperienceAssignmentModel.status == "active",
        )
    )
    if assignment is None:
        raise ValidationError("Tenant has no active Admin experience assignment to roll back.")
    latest_event = db.scalar(
        select(AuditEventModel)
        .where(
            AuditEventModel.tenant_id == tenant_id,
            AuditEventModel.action == "admin_experience.profile_assigned",
            AuditEventModel.subject_id == assignment.profile_id,
        )
        .order_by(AuditEventModel.created_at.desc())
    )
    previous_profile_id = (
        (latest_event.metadata_json or {}).get("previousProfileId")
        if latest_event is not None
        else None
    )
    if not previous_profile_id:
        raise ValidationError("No previous Admin experience assignment is available.")
    previous = db.get(AdminExperienceProfileModel, previous_profile_id)
    if previous is None or previous.status != "published":
        raise ValidationError("The previous Admin experience profile is no longer publishable.")
    return assign_profile(
        db,
        tenant_id=tenant_id,
        profile_id=previous.id,
        actor_user_id=actor_user_id,
        settings=settings,
    )


def _safe_fallback_experience(
    tenant: TenantModel,
    *,
    source: str = "safe_fallback",
) -> dict[str, Any]:
    capabilities = [
        "admin.dashboard",
        "admin.users",
        "admin.settings",
    ]
    role_policy = {
        "business_admin": ["users.read", "settings.read"],
    }
    return {
        "tenantId": tenant.id,
        "tenantSlug": tenant.slug,
        "source": source,
        "profile": {
            "profileKey": "safe-admin-only",
            "version": 0,
            "name": "Safe Admin",
            "archetype": "admin_only",
            "vertical": tenant.business_type or "custom",
            "studioMode": "disabled",
            "studioEnabled": False,
            "shellTemplate": "command",
            "capabilityFlags": capabilities,
            "themeTokens": DEFAULT_THEME_TOKENS,
            "sidebarRegistry": resolve_sidebar_routes(DEFAULT_ADMIN_ONLY_SIDEBAR),
            "sidebarReferences": DEFAULT_ADMIN_ONLY_SIDEBAR,
            "rolePolicy": role_policy,
            "layoutContract": {
                **DEFAULT_LAYOUT_CONTRACT,
                "routeManifest": manifest_pin(),
            },
            "adminSurfaceMode": "embedded",
            "whiteLabel": {"inheritFrontBrand": True, "allowOverrides": True},
            "routeValidation": validate_sidebar_routes(
                DEFAULT_ADMIN_ONLY_SIDEBAR,
                studio_mode="disabled",
                capability_flags=capabilities,
                role_policy=role_policy,
                pinned_manifest=manifest_pin(),
            ),
            "routeManifest": manifest_pin(),
            "status": "fallback",
        },
    }


def resolved_tenant_experience(db: Session, *, tenant_id: str) -> dict[str, Any]:
    tenant = db.get(TenantModel, tenant_id)
    if tenant is None:
        raise ValidationError("Tenant was not found.")
    assignment = db.scalar(
        select(TenantAdminExperienceAssignmentModel).where(
            TenantAdminExperienceAssignmentModel.tenant_id == tenant_id,
            TenantAdminExperienceAssignmentModel.status == "active",
        )
    )
    if assignment is None:
        return _safe_fallback_experience(tenant)
    profile = db.get(AdminExperienceProfileModel, assignment.profile_id)
    if profile is None or profile.status != "published":
        return _safe_fallback_experience(
            tenant,
            source="incompatible_assignment_fallback",
        )
    serialized = _serialize_profile(profile)
    if not serialized["routeValidation"]["valid"]:
        return _safe_fallback_experience(
            tenant,
            source="incompatible_assignment_fallback",
        )
    return {
        "tenantId": tenant.id,
        "tenantSlug": tenant.slug,
        "source": "published_assignment",
        "profile": serialized,
    }
