"""Permission resolution for the core layer.

Extracted from app.services.auth to break the circular import chain:
  core.security → services.auth → ... → routes.settings

Now core.security imports from core.permissions instead of services.auth.
"""
from sqlalchemy.orm import Session

from app.db.models import PermissionsList, RolePermissionsList, RolesList, UserRoleAssignmentModel, UserModel


PLATFORM_AUTHORITY_ROLES = {"platform_owner", "platform_admin", "super_admin"}


def resolve_effective_permissions(
    role_name: str,
    assigned_permissions: list[str] | None,
) -> list[str]:
    """Apply non-revocable platform authority while preserving scoped RBAC.

    Platform authority roles govern every registered business. Their tokens can
    outlive a newly deployed permission definition, so their effective grants
    must include the current platform registry rather than only the permission
    snapshot embedded at login.
    """
    normalized_role_name = (role_name or "").strip().lower()
    if normalized_role_name == 'platform_staff':
        # Support is read-only even if an old token or DB assignment contains writes.
        from app.core.authz import PERMISSION_REGISTRY
        return sorted(name for name in PERMISSION_REGISTRY if name.endswith('.read'))
    resolved = set(assigned_permissions or [])
    if normalized_role_name in PLATFORM_AUTHORITY_ROLES:
        from app.core.authz import ROLE_GRANTS

        resolved.update(ROLE_GRANTS.get(normalized_role_name, set()))
    return sorted(resolved)


from collections import OrderedDict
import time

_ROLE_CACHE_MAX = 256
_ROLE_PERMISSIONS_CACHE: OrderedDict[str, tuple[float, list[str]]] = OrderedDict()
_ROLE_CACHE_TTL = 300.0  # 5 minutes


def _set_role_cache(key: str, now: float, value: list[str]) -> None:
    _ROLE_PERMISSIONS_CACHE[key] = (now, value)
    _ROLE_PERMISSIONS_CACHE.move_to_end(key)
    while len(_ROLE_PERMISSIONS_CACHE) > _ROLE_CACHE_MAX:
        _ROLE_PERMISSIONS_CACHE.popitem(last=False)


def clear_role_permissions_cache() -> None:
    _ROLE_PERMISSIONS_CACHE.clear()


def get_permissions_by_role(role_name: str, db: Session | None = None) -> list[str]:
    """Resolve statically granted permissions for a role.

    When a DB session is available this reads the dynamic role-permission
    assignments; otherwise it falls back to the static ROLE_GRANTS dict.
    """
    normalized_role_name = (role_name or "").strip().lower()
    now = time.time()
    cached = _ROLE_PERMISSIONS_CACHE.get(normalized_role_name)
    if cached and (now - cached[0] < _ROLE_CACHE_TTL):
        _ROLE_PERMISSIONS_CACHE.move_to_end(normalized_role_name)
        return list(cached[1])

    if db is not None:
        try:
            permissions = (
                db.query(PermissionsList.permission_name)
                .join(RolePermissionsList, PermissionsList.id == RolePermissionsList.permission_id)
                .join(RolesList, RolesList.id == RolePermissionsList.role_id)
                .filter(RolesList.role_name == role_name, RolePermissionsList.status == "active")
                .all()
            )
            if permissions:
                active = {r[0] for r in permissions}
                if normalized_role_name in ROLE_GRANTS:
                    inactive = {
                        r[0]
                        for r in db.query(PermissionsList.permission_name)
                        .join(RolePermissionsList, PermissionsList.id == RolePermissionsList.permission_id)
                        .join(RolesList, RolesList.id == RolePermissionsList.role_id)
                        .filter(RolesList.role_name == role_name, RolePermissionsList.status != "active")
                        .all()
                    }
                    active = (active | set(ROLE_GRANTS[normalized_role_name])) - inactive
                result = resolve_effective_permissions(role_name, sorted(active))
                _set_role_cache(normalized_role_name, now, result)
                return result
        except Exception:
            pass

    from app.core.authz import ROLE_GRANTS

    result = sorted(ROLE_GRANTS.get(normalized_role_name, set()))
    _set_role_cache(normalized_role_name, now, result)
    return result


def get_permissions_by_user(db: Session, user: UserModel) -> list[str]:
    """One current DB projection for password login, /me and request guards.

    Built-in roles retain their code defaults until configured with DB grants.
    Custom roles never receive defaults. Inactive grants are not effective.
    """
    from app.core.authz import ROLE_GRANTS
    roles = (db.query(RolesList).join(UserRoleAssignmentModel, UserRoleAssignmentModel.role_id == RolesList.id)
             .filter(UserRoleAssignmentModel.user_id == str(user.id)).all())
    # Legacy identities may name a role without an explicit assignment row.
    if not roles:
        roles = db.query(RolesList).filter(RolesList.role_name == user.role).all()
    roles = [r for r in roles if (not r.tenant_id or r.tenant_id == user.tenant_id)
             and (not r.agency_id or r.agency_id == user.agency_id)]
    role_ids = [r.id for r in roles]
    configured = _configured_grants(db, role_ids)
    base_grants = set(ROLE_GRANTS.get(user.role, set()))
    # Agency-scoped staff receive agency-level permissions dynamically, while
    # business-scoped staff remain bounded by the selected business vertical.
    if user.role in {"staff", "agency_staff"} and user.agency_id and not user.tenant_id:
        base_grants |= set(ROLE_GRANTS.get("agency", set()))

    grants = []
    if configured:
        active = {name for status, name in configured if status == "active" and name}
        if user.role in ROLE_GRANTS or base_grants:
            inactive = {name for status, name in configured if status != "active" and name}
            active = (active | base_grants) - inactive
        grants = sorted(active)
    elif base_grants:
        grants = sorted(base_grants)
    return resolve_effective_permissions(user.role, grants)


def _configured_grants(db: Session, role_ids: list[str]):
    # Keep inactive/orphaned assignments in the result: they suppress built-in
    # fallback just as COUNT did. One fresh query supplies configuration + grants.
    if not role_ids:
        return []
    return (db.query(RolePermissionsList.status, PermissionsList.permission_name)
            .outerjoin(PermissionsList, PermissionsList.id == RolePermissionsList.permission_id)
            .filter(RolePermissionsList.role_id.in_(role_ids)).all())


def get_membership_permissions(db: Session, role_names: list[str], tenant_id: str) -> list[str]:
    """Fresh grants for this membership; inactive grants never regain defaults.

    Batches role and grant lookups into at most 2 SQL queries instead of 2*N.
    """
    from app.core.authz import ROLE_GRANTS
    unique_names = list(dict.fromkeys(role_names))
    if not unique_names:
        return []

    all_named_roles = db.query(RolesList).filter(RolesList.role_name.in_(unique_names)).all()
    roles_by_name: dict[str, list[RolesList]] = {name: [] for name in unique_names}
    for role in all_named_roles:
        roles_by_name.setdefault(role.role_name, []).append(role)

    selected_by_name: dict[str, list[str]] = {}
    all_role_ids: list[str] = []
    grants: set[str] = set()
    tenant_id_str = str(tenant_id)

    for name in unique_names:
        named_roles = roles_by_name.get(name, [])
        roles = [
            role
            for role in named_roles
            if not role.agency_id and (not role.tenant_id or str(role.tenant_id) == tenant_id_str)
        ]
        if not roles:
            # An absent built-in role uses the code-owned catalogue. A role
            # assigned to another scope must never inherit that fallback.
            if not named_roles:
                grants.update(ROLE_GRANTS.get(name, set()))
            continue
        scoped = [role for role in roles if str(role.tenant_id or "") == tenant_id_str]
        chosen = scoped or roles  # the business override wins over a same-name global role
        ids = [role.id for role in chosen]
        selected_by_name[name] = ids
        all_role_ids.extend(ids)

    grants_by_role_id: dict[str, list[tuple[str, str | None]]] = {}
    if all_role_ids:
        rows = (
            db.query(RolePermissionsList.role_id, RolePermissionsList.status, PermissionsList.permission_name)
            .outerjoin(PermissionsList, PermissionsList.id == RolePermissionsList.permission_id)
            .filter(RolePermissionsList.role_id.in_(all_role_ids))
            .all()
        )
        for role_id, status, permission_name in rows:
            grants_by_role_id.setdefault(role_id, []).append((status, permission_name))

    for name, ids in selected_by_name.items():
        configured: list[tuple[str, str | None]] = []
        for role_id in ids:
            configured.extend(grants_by_role_id.get(role_id, []))
        if configured:
            active = {permission for status, permission in configured if status == "active" and permission}
            if name in ROLE_GRANTS:
                inactive = {permission for status, permission in configured if status != "active" and permission}
                active = (active | set(ROLE_GRANTS[name])) - inactive
            grants.update(active)
        else:
            grants.update(ROLE_GRANTS.get(name, set()))
    return sorted(grants)
