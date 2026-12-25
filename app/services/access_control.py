from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.authz import PERMISSION_REGISTRY
from app.core.security import SessionContext
from app.db.models import PermissionsList, RolesList, TenantModel


PLATFORM_READ_ROLES = {"platform_owner", "platform_admin", "platform_staff", "super_admin"}
PLATFORM_MANAGE_ROLES = {"platform_admin", "super_admin", "platform_owner"}
AGENCY_ROLES = {"agency", "agency_admin", "agency_owner"}
TENANT_ROLES = {"tenant_owner", "tenant_admin", "business_admin", "commerce_admin", "hotel_admin", "travel_admin", "rental_admin", "clinic_admin", "cms_admin"}


@dataclass(frozen=True)
class PermissionScope:
    module: str
    verticals: tuple[str, ...]
    level: str


PREFIX_SCOPES: tuple[tuple[str, PermissionScope], ...] = (
    # Appointments owns its allocation checks and is independent of CMS.
    ("appointments.", PermissionScope("appointments", (), "tenant")),
    ("discounts.", PermissionScope("discounts", (), "tenant")),
    # Restaurant is a shared Business module. Its allocation and feature gates
    # are evaluated by the Restaurant service, independently of vertical packs.
    ("restaurant.", PermissionScope("restaurant", (), "tenant")),
    ("growth.", PermissionScope("growth", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("finance.module.", PermissionScope("ledger", (), "platform")),
    ("finance.", PermissionScope("ledger", (), "tenant")),
    ("auth.", PermissionScope("identity", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("business.", PermissionScope("business", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("commerce.", PermissionScope("commerce", ("commerce", "ecommerce"), "tenant")),
    ("travel.", PermissionScope("travel", ("travel",), "tenant")),
    ("hotel.", PermissionScope("hotel", ("hotel",), "tenant")),
    ("real_estate.", PermissionScope("real_estate", ("real_estate",), "tenant")),
    ("rental.", PermissionScope("rental", ("rental",), "tenant")),
    ("clinic.", PermissionScope("clinic", ("clinic",), "tenant")),
    ("media.", PermissionScope("media", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("publishing.", PermissionScope("website", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("forms.", PermissionScope("forms", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("email.", PermissionScope("email", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("imports.", PermissionScope("imports", ("portfolio", "cms", "commerce", "ecommerce", "rental"), "tenant")),
    ("messaging.", PermissionScope("messaging", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("seo.", PermissionScope("seo", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("kcp.", PermissionScope("website", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("templates.", PermissionScope("templates", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "shared")),
    ("adaptations.", PermissionScope("adaptations", (), "shared")),
    ("source.", PermissionScope("source", (), "shared")),
    ("developer_kits.", PermissionScope("developer_kits", (), "shared")),
    ("companion.", PermissionScope("companion", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("ai.", PermissionScope("intelligence", ("portfolio", "cms", "commerce", "ecommerce", "hotel", "travel", "rental"), "tenant")),
    ("commercial.", PermissionScope("commercial", (), "shared")),
    ("data.", PermissionScope("data-explorer", (), "shared")),


    ("governance.", PermissionScope("governance", (), "platform")),
    ("sync.", PermissionScope("synchronization", (), "platform")),
    ("ops.", PermissionScope("operations", (), "platform")),
    ("platform.", PermissionScope("platform", (), "platform")),
    ("system.", PermissionScope("platform", (), "platform")),
    ("knowledge.", PermissionScope("knowledge", (), "shared")),
    ("website.", PermissionScope("website", (), "shared")),
    ("bizcred.", PermissionScope("bizcred", (), "tenant")),
    ("users.", PermissionScope("platform", (), "tenant")),
    ("settings.", PermissionScope("platform", (), "tenant")),
)


def permission_scope(permission_name: str) -> PermissionScope:
    normalized = (permission_name or "").strip().lower()
    for prefix, scope in PREFIX_SCOPES:
        if normalized.startswith(prefix):
            return scope
    return PermissionScope("unmapped", (), "unmapped")


def permission_catalog() -> list[dict[str, object]]:
    return [
        {
            "permission": name,
            "description": description,
            "module": permission_scope(name).module,
            "verticals": list(permission_scope(name).verticals),
            "scope": permission_scope(name).level,
            "registryStatus": "registered",
        }
        for name, description in sorted(PERMISSION_REGISTRY.items())
    ]


# Permission identities remain granular. These links use the existing capability
# catalogue and Blueprint controls; labels and role names never imply grants.
RESOURCE_CAPABILITIES = {
    'growth.posts': 'growth-studio', 'growth.connections': 'growth-studio', 'growth.keywords': 'growth-studio',
    'commerce.catalog': 'commerce.catalog', 'commerce.inventory': 'commerce.inventory',
    'commerce.pricing': 'commerce.catalog', 'commerce.finance': 'commerce.checkout',
    'commerce.orders': 'commerce.checkout',
    'commerce.fulfillment': 'commerce.checkout', 'commerce.evidence': 'commerce.checkout',
    'commerce.compatibility': 'commerce.catalog', 'commerce.reconciliation': 'commerce.checkout',
    'publishing.pages': 'website', 'publishing.blueprints': 'website',
    'publishing.drafts': 'studio', 'publishing.reviews': 'studio',
    'publishing.discovery': 'website', 'seo': 'seo-suite',
    'ai.runtime': 'tenant-ai-governance', 'ai.prompts': 'tenant-ai-governance',
}
RESOURCE_FEATURES = {
    'hotel.properties': {'room-types', 'amenity-manager', 'hotel-overview', 'hotel-policies'}, 'hotel.rooms': {'rooms', 'availability'},
    'hotel.reservations': {'hotel-bookings'}, 'hotel.staff': {'hotel-staff'},
    'hotel.operations': {'housekeeping', 'maintenance'},
    'travel.packages': {'travel-packages', 'travel-departures', 'travel-hotels', 'travel-activities', 'travel-transfers', 'travel-locations'},
    'travel.leads': {'travel-leads'}, 'travel.customers': {'travel-customers'},
    'travel.bookings': {'travel-bookings'}, 'travel.finance': {'travel-invoices', 'travel-invoice-settings'},
}
MODULE_CONTROLS = {
    'commerce': {'commerce', 'ecommerce', 'catalog'}, 'hotel': {'hotel'}, 'travel': {'travel'}, 'rental': {'rental'},
    'forms': {'forms'}, 'seo': {'seo'}, 'intelligence': {'prompts-tenant', 'kalpbodh', 'ai'},
}


def business_permission_policy(db: Session, tenant: TenantModel) -> dict:
    """Read current business ceilings once per projection/request; never seed or cache."""
    from app.services.capabilities import enabled_verticals
    from app.services.capability_policy import tenant_capability_policy
    from app.services.capability_policy import read_business_controls
    from app.core.config import get_settings
    from app.db.mongo import get_runtime_mongo_database
    from app.services.cms_features import preferences
    from app.services.features.resolver import resolve_effective_features
    if not tenant or not tenant.mongo_db_name:
        raise HTTPException(403, 'Select a registered business.')
    capabilities, _ = tenant_capability_policy(db, tenant)
    modules, features, document = read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name)
    runtime = get_runtime_mongo_database(get_settings(), database_name=tenant.mongo_db_name)
    hotel_controls = runtime['business_feature_controls'].find_one({'_id':'hotel'}) or {}
    return {'verticals': enabled_verticals(tenant.vertical_packs),
            'capabilities': set(capabilities['codes']), 'modules': modules, 'features': features,
            'standardFeatures': resolve_effective_features(document, bypass_cache=True)['effectiveMap'],
            'cms': preferences(document), 'hotelFlags': hotel_controls.get('flags') or {}}


def permission_available(permission: str, policy: dict) -> bool:
    """Vertical ceiling, then current activation/entitlement. Does not grant an action."""
    if permission not in PERMISSION_REGISTRY:
        return False
    scope = permission_scope(permission)
    if scope.level in {'platform', 'unmapped'}:
        return False
    from app.services.capabilities import enabled_verticals
    # CMS is common to every business, including new verticals. Operational
    # domains still require their own canonical pack; CMS cannot unlock them.
    if scope.verticals and not (set(enabled_verticals(scope.verticals)) & (set(policy['verticals']) | {'portfolio'})):
        return False
    resource = permission.rsplit('.', 1)[0]
    required = RESOURCE_CAPABILITIES.get(resource)
    if permission.endswith('.read') and resource in {'commerce.orders', 'commerce.finance', 'commerce.fulfillment', 'commerce.evidence', 'commerce.reconciliation'}:
        # Catalogue mode preserves explicit access to historical business records.
        # No read grant is manufactured and no new-sale action is enabled.
        required = 'commerce.catalog'
    if required and required not in policy['capabilities']:
        return False
    modules = policy['modules']
    aliases = MODULE_CONTROLS.get(scope.module)
    if aliases and isinstance(modules, list) and not aliases.intersection(modules):
        return False
    features = policy['features']
    keys = RESOURCE_FEATURES.get(resource)
    if keys and isinstance(features, list):
        domain_features = set().union(*(v for k, v in RESOURCE_FEATURES.items() if k.startswith(scope.module + '.')))
        if domain_features.intersection(features) and not keys.intersection(features):
            return False
    if resource == 'commerce.inventory':
        from app.services.features.registry import FEATURE_INVENTORY_STOCK
        if not policy['standardFeatures'][FEATURE_INVENTORY_STOCK]:
            return False
    if resource == 'hotel.operations' and all(policy.get('hotelFlags', {}).get(key, True) is False for key in ('housekeeping', 'maintenance')):
        return False
    if scope.module == 'forms' and not policy['cms']['forms']:
        return False
    return True


def business_permissions(db: Session, tenant: TenantModel, grants, *, policy=None) -> list[str]:
    ceiling = policy if policy is not None else business_permission_policy(db, tenant)
    return sorted({name for name in grants or [] if permission_available(name, ceiling)})


def request_vertical(request):
    path = request.url.path.removeprefix('/api') + '/'
    return next((domain for prefix, domain in (
        ('/commerce/', 'commerce'), ('/mobile/commerce/', 'commerce'),
        ('/hotel/', 'hotel'), ('/kalp-hotel/api/', 'hotel'),
        ('/travel/', 'travel'), ('/kalp-travel/api/', 'travel'),
    ) if path.startswith(prefix)), None)


def apply_guest_business_permissions(db, session, request):
    if not session.tenant_id or session.tenant_id == 'platform_control':
        return session
    tenant = db.get(TenantModel, session.tenant_id)
    if not tenant:
        raise HTTPException(403, 'Selected business context could not be verified.')
    from app.services.capabilities import enabled_verticals
    verticals = enabled_verticals(tenant.vertical_packs)
    domain = request_vertical(request)
    if domain and domain not in verticals:
        raise HTTPException(403, 'This capability is unavailable in the selected business.')
    grants = [p for p in session.permissions or [] if not permission_scope(p).verticals or
        (verticals | {'portfolio'}).intersection(enabled_verticals(permission_scope(p).verticals))]
    return session.model_copy(update={'permissions': grants})


def apply_business_permissions(db: Session, session: SessionContext, request=None) -> SessionContext:
    if not session.user_id or not session.tenant_id or session.tenant_id == 'platform_control':
        return session
    tenant = db.get(TenantModel, session.tenant_id)
    if not tenant or tenant.mongo_db_name != session.tenant_db_name:
        raise HTTPException(403, 'Selected business context could not be verified.')
    policy = business_permission_policy(db, tenant)
    if request is not None:
        domain = request_vertical(request)
        if domain and (domain not in policy['verticals'] or isinstance(policy['modules'], list)
                       and not MODULE_CONTROLS[domain].intersection(policy['modules'])):
            raise HTTPException(403, 'This capability is unavailable in the selected business.')
    grants = business_permissions(db, tenant, session.permissions, policy=policy)
    # Keep existing control-plane grants available to their own endpoint guards.
    # They never restore a removed hotel/travel/commerce/CMS action.
    if session.role in PLATFORM_READ_ROLES | AGENCY_ROLES:
        grants.extend(p for p in session.permissions or [] if permission_scope(p).level == 'platform')
    return session.model_copy(update={'permissions': sorted(set(grants))})


def explain_access_decision(
    session: SessionContext,
    permission_name: str,
    *,
    tenant_verticals: tuple[str, ...] = (),
) -> dict[str, object]:
    """Explain the current principal's effective access without changing it.

    This is deliberately self-only: callers cannot select another principal,
    tenant, agency, role, or database. The authenticated session remains the
    authority and scope readiness is reported separately from the grant.
    """

    if not session.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    normalized = (permission_name or "").strip().lower()
    if normalized not in PERMISSION_REGISTRY:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Permission is not registered in the canonical access catalogue.",
        )

    scope = permission_scope(normalized)
    effective_permissions = set(session.permissions or [])
    permission_granted = normalized in effective_permissions
    selected_business = bool(
        session.tenant_id
        and session.tenant_id != "platform_control"
        and session.tenant_slug
    )
    from app.services.capabilities import enabled_verticals
    verticals = tuple(sorted(enabled_verticals(tenant_verticals)))

    scope_ready = True
    scope_reason = "This permission does not require a selected business."
    vertical_status = "not_applicable"
    if scope.level == "tenant":
        if not selected_business:
            scope_ready = False
            scope_reason = "Select an authorized business before using this tenant-scoped capability."
            vertical_status = "not_evaluated"
        elif scope.verticals and verticals:
            if (set(verticals) | {'portfolio'}).intersection(enabled_verticals(scope.verticals)):
                scope_reason = "The selected business supports this permission's vertical scope."
                vertical_status = "matched"
            else:
                scope_ready = False
                scope_reason = "The selected business vertical does not support this permission."
                vertical_status = "mismatched"
        elif scope.verticals:
            scope_ready = False
            scope_reason = "The selected business vertical configuration is unavailable."
            vertical_status = "unverified"

    allowed = permission_granted and scope_ready
    if not permission_granted:
        decision_reason = "The effective authenticated session does not grant this permission."
    elif not scope_ready:
        decision_reason = scope_reason
    else:
        decision_reason = "The effective authenticated session grants this permission in the resolved scope."

    return {
        "contractVersion": "1.0.0",
        "projectionStatus": "DERIVED_READ_ONLY_NOT_AUTHORIZATION_OVERRIDE",
        "permission": {
            "name": normalized,
            "description": PERMISSION_REGISTRY[normalized],
            "module": scope.module,
            "scope": scope.level,
            "verticals": list(scope.verticals),
        },
        "principal": {
            "role": session.role,
            "scope": (
                "selected_business"
                if selected_business
                else "agency"
                if session.agency_id
                else "platform"
            ),
        },
        "selectedBusiness": {
            "selected": selected_business,
            "slug": session.tenant_slug if selected_business else None,
            "verticals": list(verticals),
            "verticalStatus": vertical_status,
        },
        "decision": {
            "allowed": allowed,
            "permissionGranted": permission_granted,
            "scopeReady": scope_ready,
            "reason": decision_reason,
            "grantAuthority": "authenticated-session.effective-permissions",
            "scopeAuthority": "business-core.authenticated-selected-business",
        },
        "invariants": [
            "This endpoint explains only the current authenticated principal.",
            "The caller cannot select a tenant database through this endpoint.",
            "This projection cannot grant, revoke, or override access.",
        ],
    }


def require_access_control_reader(session: SessionContext) -> SessionContext:
    if not session.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    if session.role not in PLATFORM_READ_ROLES | AGENCY_ROLES | TENANT_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access Control is unavailable for this role.")
    return session


def require_access_control_manager(session: SessionContext) -> SessionContext:
    require_access_control_reader(session)
    if session.role not in PLATFORM_MANAGE_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a platform administrator may change the permission registry or grants.",
        )
    return session


def require_platform_access_reader(session: SessionContext) -> SessionContext:
    require_access_control_reader(session)
    if session.role not in PLATFORM_READ_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Raw platform role and permission records are unavailable outside platform scope.",
        )
    return session


def authorize_requested_scope(
    db: Session,
    session: SessionContext,
    *,
    agency_id: str | None,
    tenant_id: str | None,
) -> tuple[str | None, str | None]:
    require_access_control_reader(session)
    if session.role in PLATFORM_READ_ROLES:
        return agency_id, tenant_id

    if session.role in AGENCY_ROLES:
        effective_agency = str(session.agency_id or "")
        if agency_id and str(agency_id) != effective_agency:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Agency scope is outside the authenticated principal.")
        if tenant_id:
            tenant = db.get(TenantModel, tenant_id)
            if tenant is None or str(tenant.agency_id or "") != effective_agency:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Tenant is outside the authenticated agency.")
        return effective_agency, tenant_id

    effective_tenant = str(session.tenant_id or "")
    if agency_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Tenant roles cannot select an agency scope.")
    if tenant_id and str(tenant_id) != effective_tenant:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Tenant scope is outside the authenticated principal.")
    return None, effective_tenant


def authorize_role_and_permission_mutation(
    db: Session,
    session: SessionContext,
    *,
    role_id: str,
    permission_id: str,
    granting: bool = True,
) -> tuple[RolesList, PermissionsList]:
    require_access_control_reader(session)
    role = db.get(RolesList, role_id)
    permission = db.get(PermissionsList, permission_id)
    if role is None or permission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role or permission not found.")

    if session.role in TENANT_ROLES:
        if str(role.tenant_id or "") != str(session.tenant_id or ""):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cannot mutate permissions on a role outside your tenant.")
    elif session.role in AGENCY_ROLES:
        if str(role.agency_id or "") != str(session.agency_id or ""):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cannot mutate permissions on a role outside your agency.")
    elif session.role not in PLATFORM_MANAGE_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only authorized roles may change permission grants.")
    if not granting:
        return role, permission
    scope = permission_scope(permission.permission_name)
    if permission.permission_name not in PERMISSION_REGISTRY:
        raise HTTPException(409, 'Unregistered permissions cannot be granted.')
    if role.tenant_id:
        tenant = db.get(TenantModel, role.tenant_id)
        if not tenant or permission.permission_name not in business_permissions(db, tenant, [permission.permission_name]):
            raise HTTPException(409, 'Permission is unavailable in this business vertical or enabled features.')
    return role, permission
