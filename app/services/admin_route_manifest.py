from __future__ import annotations

import hashlib
import json
from typing import Any

from app.core.authz import PERMISSION_REGISTRY


MANIFEST_VERSION = "1.0.0-candidate.1"
MANIFEST_ID = f"admin-route-manifest/{MANIFEST_VERSION}"

# Solution capabilities are composition flags, not user permissions. They
# decide which code-owned modules a profile may select. Route permissions are
# separately resolved through the canonical Business Core permission registry.
ADMIN_CAPABILITY_REGISTRY: dict[str, str] = {
    "admin.dashboard": "Core Business dashboard.",
    "admin.users": "Business user and role administration.",
    "admin.settings": "Business configuration workspace.",
    "cms.content": "CMS page and content management.",
    "cms.media": "Shared Business media management.",
    "forms.manage": "Form definition and submission management.",
    "commerce.catalog": "Commerce catalog administration.",
    "commerce.orders": "Commerce order operations.",
    "commerce.customers": "Commerce customer administration.",
    "commerce.pricing": "Commerce pricing administration.",
    "branding.manage": "Business branding workspace.",
    "seo.manage": "SEO analysis and publishing workspace.",
    "sync.manage": "Business synchronization workspace.",
    "knowledge.read": "Business Knowledge workspace.",
    "qa.manage": "Business QA issue workspace.",
    "ai.runtime": "Governed KalpBodh workspace.",
    "studio.editing": "Governed Studio editing workspace.",
}


def _entry(
    *,
    route_key: str,
    path_template: str,
    navigation_path: str,
    module_key: str,
    required_capabilities: list[str],
    required_permissions: list[str],
    studio_requirement: str = "none",
) -> dict[str, Any]:
    return {
        "routeKey": route_key,
        "pathTemplate": path_template,
        "navigationPath": navigation_path,
        "moduleKey": module_key,
        "scopeTypes": ["tenant"],
        "routeKind": "page",
        "requiredCapabilities": required_capabilities,
        "requiredPermissions": required_permissions,
        "requiredBindings": [],
        "studioRequirement": studio_requirement,
        "shellSlots": ["primary-navigation"],
        "experiencePolicy": {
            "responsiveProfile": "admin-responsive-v1",
            "accessibilityProfile": "wcag-2.2-aa",
            "directAccessPolicy": "authorized",
        },
        "availability": "active",
    }


# This is deliberately a reviewed subset of compiled, stable tenant routes.
# Dzinly route references remain invalid until their pages and domain guards
# exist in Kalp Admin; a profile cannot make those routes executable.
_ENTRIES = [
    _entry(
        route_key="tenant.dashboard",
        path_template="/{tenantSlug}/dashboard",
        navigation_path="/dashboard",
        module_key="business-core",
        required_capabilities=["admin.dashboard"],
        required_permissions=[],
    ),
    _entry(
        route_key="tenant.users",
        path_template="/{tenantSlug}/users",
        navigation_path="/users",
        module_key="identity",
        required_capabilities=["admin.users"],
        required_permissions=["users.read"],
    ),
    _entry(
        route_key="tenant.settings",
        path_template="/{tenantSlug}/settings",
        navigation_path="/settings",
        module_key="settings",
        required_capabilities=["admin.settings"],
        required_permissions=["settings.read"],
    ),
    _entry(
        route_key="tenant.cms.pages",
        path_template="/{tenantSlug}/cms/pages",
        navigation_path="/cms/pages",
        module_key="cms",
        required_capabilities=["cms.content"],
        required_permissions=["publishing.pages.read"],
    ),
    _entry(
        route_key="tenant.cms.media",
        path_template="/{tenantSlug}/cms/media",
        navigation_path="/cms/media",
        module_key="media",
        required_capabilities=["cms.media"],
        required_permissions=["publishing.pages.read"],
    ),
    _entry(
        route_key="tenant.forms",
        path_template="/{tenantSlug}/forms",
        navigation_path="/forms",
        module_key="forms",
        required_capabilities=["forms.manage"],
        required_permissions=["publishing.pages.read"],
    ),
    _entry(
        route_key="tenant.commerce.catalog",
        path_template="/{tenantSlug}/catalog/products",
        navigation_path="/catalog/products",
        module_key="commerce",
        required_capabilities=["commerce.catalog"],
        required_permissions=["commerce.catalog.read"],
    ),
    _entry(
        route_key="tenant.commerce.orders",
        path_template="/{tenantSlug}/commerce/orders",
        navigation_path="/commerce/orders",
        module_key="commerce",
        required_capabilities=["commerce.orders"],
        required_permissions=["commerce.orders.read"],
    ),
    _entry(
        route_key="tenant.commerce.customers",
        path_template="/{tenantSlug}/commerce/customers",
        navigation_path="/commerce/customers",
        module_key="commerce",
        required_capabilities=["commerce.customers"],
        required_permissions=["commerce.customers.read"],
    ),
    _entry(
        route_key="tenant.commerce.pricing",
        path_template="/{tenantSlug}/commerce/pricing",
        navigation_path="/commerce/pricing",
        module_key="commerce",
        required_capabilities=["commerce.pricing"],
        required_permissions=["commerce.pricing.read"],
    ),
    _entry(
        route_key="tenant.branding",
        path_template="/{tenantSlug}/branding",
        navigation_path="/branding",
        module_key="branding",
        required_capabilities=["branding.manage"],
        required_permissions=["publishing.blueprints.read"],
    ),
    _entry(
        route_key="tenant.seo",
        path_template="/{tenantSlug}/seo",
        navigation_path="/seo",
        module_key="seo",
        required_capabilities=["seo.manage"],
        required_permissions=["publishing.pages.read"],
    ),
    _entry(
        route_key="tenant.sync",
        path_template="/{tenantSlug}/sync",
        navigation_path="/sync",
        module_key="sync",
        required_capabilities=["sync.manage"],
        required_permissions=["sync.connections.read"],
    ),
    _entry(
        route_key="tenant.knowledge",
        path_template="/{tenantSlug}/knowledge",
        navigation_path="/knowledge",
        module_key="knowledge",
        required_capabilities=["knowledge.read"],
        required_permissions=["knowledge.read"],
    ),
    _entry(
        route_key="tenant.qa",
        path_template="/{tenantSlug}/qa/issues",
        navigation_path="/qa/issues",
        module_key="qa",
        required_capabilities=["qa.manage"],
        required_permissions=["publishing.pages.read"],
    ),
    _entry(
        route_key="tenant.kalpbodh",
        path_template="/{tenantSlug}/kalpbodh",
        navigation_path="/kalpbodh",
        module_key="intelligence",
        required_capabilities=["ai.runtime"],
        required_permissions=["ai.runtime.read"],
    ),
    _entry(
        route_key="tenant.studio",
        path_template="/{tenantSlug}/studio",
        navigation_path="/studio",
        module_key="studio",
        required_capabilities=["studio.editing"],
        required_permissions=["publishing.pages.read"],
        studio_requirement="editor",
    ),
]

ADMIN_ROUTE_MANIFEST = {entry["routeKey"]: entry for entry in _ENTRIES}


def _manifest_checksum() -> str:
    encoded = json.dumps(_ENTRIES, sort_keys=True, separators=(",", ":")).encode()
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def route_manifest_projection() -> dict[str, Any]:
    return {
        "manifestId": MANIFEST_ID,
        "schemaVersion": "1.0.0",
        "manifestVersion": MANIFEST_VERSION,
        "authority": "kalp-business-api",
        "owner": "kalp-admin/admin-ia",
        "status": "candidate-local",
        "checksum": _manifest_checksum(),
        "capabilities": [
            {"key": key, "description": description}
            for key, description in sorted(ADMIN_CAPABILITY_REGISTRY.items())
        ],
        "routes": [dict(entry) for entry in _ENTRIES],
        "policy": (
            "Profiles select code-owned route keys. They cannot supply paths, "
            "permissions, capabilities, modules or Studio requirements."
        ),
    }


def manifest_pin() -> dict[str, str]:
    projection = route_manifest_projection()
    return {
        "manifestVersion": str(projection["manifestVersion"]),
        "checksum": str(projection["checksum"]),
    }


def resolve_sidebar_routes(sidebar: list[dict[str, Any]]) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    for item in sidebar:
        route_key = str(item.get("routeKey") or "")
        manifest = ADMIN_ROUTE_MANIFEST.get(route_key)
        projected = {
            "routeKey": route_key,
            "key": item.get("key") or route_key,
            "label": item.get("label") or route_key,
            "group": item.get("group") or "workspace",
            "order": item.get("order") or 0,
        }
        if manifest is not None:
            projected.update(
                {
                    "route": manifest["navigationPath"],
                    "requiredCapabilities": list(manifest["requiredCapabilities"]),
                    "requiredPermissions": list(manifest["requiredPermissions"]),
                    "moduleKey": manifest["moduleKey"],
                    "studioRequirement": manifest["studioRequirement"],
                }
            )
        resolved.append(projected)
    return resolved


def validate_sidebar_routes(
    sidebar: list[dict[str, Any]],
    *,
    studio_mode: str,
    capability_flags: list[str],
    role_policy: dict[str, Any] | None = None,
    pinned_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    profile_capabilities = set(capability_flags)
    unknown_profile_capabilities = sorted(
        profile_capabilities.difference(ADMIN_CAPABILITY_REGISTRY)
    )
    role_permissions = {
        str(permission)
        for permissions in (role_policy or {}).values()
        if isinstance(permissions, list)
        for permission in permissions
    }
    errors: list[str] = []
    results: list[dict[str, Any]] = []
    if unknown_profile_capabilities:
        errors.append(
            "Unknown profile capabilities: " + ", ".join(unknown_profile_capabilities)
        )
    unknown_role_permissions = sorted(role_permissions.difference(PERMISSION_REGISTRY))
    if unknown_role_permissions:
        errors.append(
            "Unknown role permissions: " + ", ".join(unknown_role_permissions)
        )
    current_pin = manifest_pin()
    if pinned_manifest is not None and (
        pinned_manifest.get("manifestVersion") != current_pin["manifestVersion"]
        or pinned_manifest.get("checksum") != current_pin["checksum"]
    ):
        errors.append("Profile route-manifest pin does not match the executable manifest.")

    for item in sidebar:
        route_key = str(item.get("routeKey") or "")
        manifest = ADMIN_ROUTE_MANIFEST.get(route_key)
        route_errors: list[str] = []
        if not route_key:
            route_errors.append(
                "A code-owned routeKey is required; literal route paths are not accepted."
            )
        elif manifest is None:
            route_errors.append("Route key is not present in the Admin Route Manifest.")
        else:
            required_capabilities = set(manifest["requiredCapabilities"])
            required_permissions = set(manifest["requiredPermissions"])
            if not required_capabilities.issubset(profile_capabilities):
                missing = sorted(required_capabilities.difference(profile_capabilities))
                route_errors.append(
                    "Profile is missing required capabilities: " + ", ".join(missing)
                )
            if not required_permissions.issubset(PERMISSION_REGISTRY):
                route_errors.append(
                    "Route contract references an unknown canonical permission."
                )
            if required_permissions and not required_permissions.issubset(role_permissions):
                missing = sorted(required_permissions.difference(role_permissions))
                route_errors.append(
                    "Role policy does not grant route permissions: " + ", ".join(missing)
                )
            if manifest["studioRequirement"] != "none" and studio_mode == "disabled":
                route_errors.append("Studio route is forbidden when Studio is disabled.")
        if route_errors:
            errors.extend(f"{item.get('key') or route_key}: {message}" for message in route_errors)
        results.append(
            {
                "routeKey": route_key,
                "key": item.get("key"),
                "pathTemplate": manifest["pathTemplate"] if manifest else None,
                "status": "valid" if not route_errors else "invalid",
                "errors": route_errors,
            }
        )
    return {
        "valid": not errors,
        "manifestVersion": current_pin["manifestVersion"],
        "checksum": current_pin["checksum"],
        "errors": errors,
        "routes": results,
    }
