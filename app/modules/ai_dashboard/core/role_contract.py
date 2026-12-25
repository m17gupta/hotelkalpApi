from __future__ import annotations

from typing import Any

# Kalpzero canonical role profiles.
ROLE_PROFILES = (
    "platform_owner",
    "platform_admin",
    "tenant_owner",
    "tenant_admin",
    "staff",
    "ai_agent",
    "viewer",
)

ROLE_PROFILE_META: dict[str, dict[str, Any]] = {
    "platform_owner": {
        "label": "Super Admin",
        "rank": 10,
        "hint": "Full platform governance across tenants and system contracts.",
    },
    "platform_admin": {
        "label": "Platform Admin",
        "rank": 8,
        "hint": "Platform operations without ownership-level controls.",
    },
    "tenant_owner": {
        "label": "Tenant Owner",
        "rank": 7,
        "hint": "Commercial and operational control for assigned tenant.",
    },
    "tenant_admin": {
        "label": "Tenant Admin",
        "rank": 5,
        "hint": "Tenant operations for catalog/content/settings.",
    },
    "staff": {
        "label": "Staff",
        "rank": 2,
        "hint": "Day-to-day workspace operations with scoped mutation.",
    },
    "ai_agent": {
        "label": "AI Agent",
        "rank": 1,
        "hint": "Automation principal in bounded read-safe mode.",
    },
    "viewer": {
        "label": "Viewer",
        "rank": 0,
        "hint": "Read-only workspace oversight.",
    },
}

ROLE_SWITCH_MATRIX: dict[str, list[str]] = {
    "platform_owner": ["platform_owner", "platform_admin", "tenant_owner", "tenant_admin", "staff", "ai_agent", "viewer"],
    "platform_admin": ["platform_admin", "tenant_owner", "tenant_admin", "staff", "ai_agent", "viewer"],
    "tenant_owner": ["tenant_owner", "tenant_admin", "staff", "ai_agent", "viewer"],
    "tenant_admin": ["tenant_admin", "staff", "ai_agent", "viewer"],
    "staff": ["staff", "ai_agent", "viewer"],
    "ai_agent": ["ai_agent", "viewer"],
    "viewer": ["viewer"],
}

# Existing Kalptree app roles used across routers/UI.
APP_ROLES = ("super_admin", "business_admin", "business_manager", "operator", "viewer")

PROFILE_TO_APP_ROLE: dict[str, str] = {
    "platform_owner": "super_admin",
    "platform_admin": "super_admin",
    "tenant_owner": "business_admin",
    "tenant_admin": "business_manager",
    "staff": "operator",
    "ai_agent": "viewer",
    "viewer": "viewer",
}

APP_TO_PROFILE: dict[str, str] = {
    "super_admin": "platform_owner",
    "business_admin": "tenant_owner",
    "business_manager": "tenant_admin",
    "operator": "staff",
    "viewer": "viewer",
}

# Aliases accepted from legacy Kalptree + Kalpzero seeds.
ROLE_PROFILE_ALIASES: dict[str, str] = {
    "super_admin": "platform_owner",
    "platform_owner": "platform_owner",
    "platform_admin": "platform_admin",
    "owner": "tenant_owner",
    "tenant_owner": "tenant_owner",
    "admin": "tenant_owner",
    "business_admin": "tenant_owner",
    "tenant_admin": "tenant_admin",
    "manager": "tenant_admin",
    "business_manager": "tenant_admin",
    "staff": "staff",
    "operator": "staff",
    "ai_agent": "ai_agent",
    "service_account": "ai_agent",
    "viewer": "viewer",
    "read_only": "viewer",
}

READ_ONLY_PROFILES = {"ai_agent", "viewer"}
WRITE_APP_ROLES = {"super_admin", "business_admin", "business_manager", "operator"}

# Imported from Kalpzero role scope docs and adapted to current route surface.
ADMIN_ROUTE_SCOPE_RULES: list[dict[str, Any]] = [
    {"pathPrefix": "/admin/registry", "allowedProfiles": ["platform_owner", "platform_admin"]},
    {"pathPrefix": "/admin/languages", "allowedProfiles": ["platform_owner", "platform_admin"]},
    {"pathPrefix": "/admin/businesses", "allowedProfiles": ["platform_owner", "platform_admin"]},
    {"pathPrefix": "/admin/billing", "allowedProfiles": ["platform_owner", "platform_admin"]},
    {"pathPrefix": "/admin/logs", "allowedProfiles": ["platform_owner", "platform_admin"]},
    {"pathPrefix": "/admin/permissions", "allowedProfiles": ["platform_owner", "platform_admin"]},
    {"pathPrefix": "/sentinel", "allowedProfiles": ["platform_owner", "platform_admin"]},
    {"pathPrefix": "/orchestrator", "allowedProfiles": list(ROLE_PROFILES)},
    {"pathPrefix": "/workspace", "allowedProfiles": list(ROLE_PROFILES)},
    {"pathPrefix": "/ai-training", "allowedProfiles": list(ROLE_PROFILES)},
    {"pathPrefix": "/kalpbodh", "allowedProfiles": list(ROLE_PROFILES)},
    {"pathPrefix": "/terminal", "allowedProfiles": list(ROLE_PROFILES)},
    {"pathPrefix": "/home", "allowedProfiles": list(ROLE_PROFILES)},
    {"pathPrefix": "/navigation", "allowedProfiles": list(ROLE_PROFILES)},
    {"pathPrefix": "/link", "allowedProfiles": list(ROLE_PROFILES)},
]


def normalize_role_profile(role: str | None, tenant_id: str | None = None) -> str:
    raw = str(role or "").strip().lower()
    if raw in ROLE_PROFILE_ALIASES:
        return ROLE_PROFILE_ALIASES[raw]
    if raw in ROLE_PROFILES:
        return raw
    if not raw:
        return "tenant_owner" if tenant_id else "platform_owner"
    # Unknown custom roles fail-safe to read-only.
    return "viewer"


def role_profile_from_app(app_role: str | None, tenant_id: str | None = None) -> str:
    raw = str(app_role or "").strip().lower()
    if raw in APP_TO_PROFILE:
        return APP_TO_PROFILE[raw]
    return normalize_role_profile(app_role, tenant_id)


def normalize_app_role(role: str | None, tenant_id: str | None = None) -> str:
    profile = normalize_role_profile(role, tenant_id)
    return PROFILE_TO_APP_ROLE.get(profile, "viewer")


def is_super_admin_role(role: str | None, tenant_id: str | None = None) -> bool:
    return normalize_app_role(role, tenant_id) == "super_admin"


def is_tenant_scoped_role(role: str | None, tenant_id: str | None = None) -> bool:
    return normalize_app_role(role, tenant_id) != "super_admin"


def can_write_role(role: str | None, tenant_id: str | None = None) -> bool:
    return normalize_app_role(role, tenant_id) in WRITE_APP_ROLES


def build_role_contract_snapshot() -> dict[str, Any]:
    return {
        "role_profiles": list(ROLE_PROFILES),
        "app_roles": list(APP_ROLES),
        "profile_meta": ROLE_PROFILE_META,
        "aliases": ROLE_PROFILE_ALIASES,
        "profile_to_app_role": PROFILE_TO_APP_ROLE,
        "role_switch_matrix": ROLE_SWITCH_MATRIX,
        "read_only_profiles": sorted(READ_ONLY_PROFILES),
        "route_scope_rules": ADMIN_ROUTE_SCOPE_RULES,
    }
