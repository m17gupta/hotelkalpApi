import base64
import hashlib
import hmac
import secrets
from types import SimpleNamespace
from typing import Any
try:
    import bcrypt  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    bcrypt = None
from fastapi import HTTPException, status
from sqlalchemy import select, and_, or_, any_, func
from sqlalchemy.orm import Session
from app.db.session import get_db_session
from app.core.config import get_settings
from app.db.models import TenantModel, UserModel, AgencyModel, PermissionsList, RolePermissionsList, UserRoleAssignmentModel, RolesList
from app.schemas.requests import RegisterRequest, UpdateProfileRequest
from app.core.passwords import generate_password


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(raw: str) -> bytes:
    padded = raw + "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def hash_password(password: str) -> str:
    if bcrypt is not None and get_settings().env not in {"test", "testing"}:
        salt = bcrypt.gensalt()
        return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")

    iterations = 600_000
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=32)
    return f"pbkdf2_sha256${iterations}${_b64encode(salt)}${_b64encode(derived)}"

def verify_password(password: str, hashed: str) -> bool:
    if hashed.startswith("pbkdf2_sha256$"):
        try:
            _, iterations, salt, expected = hashed.split("$", 3)
            iterations_int = int(iterations)
        except ValueError:
            return False

        derived = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), _b64decode(salt), iterations_int, dklen=32
        )
        return hmac.compare_digest(_b64encode(derived), expected)

    if bcrypt is None:
        return False

    return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))


def normalize_identity_email(email: str) -> str:
    return email.strip().lower()


def create_user(
    db: Session,
    payload: RegisterRequest,
) -> Any:
    normalized_email = normalize_identity_email(payload.email)
    role = (payload.role or "customer").lower()
    tenant_id: str | None = None
    agency_id: str | None = None
    
    tenant_info = db.scalar(select(TenantModel).where(TenantModel.slug == payload.tenant_slug)) if payload.tenant_slug else None
    
    if role in {"agency", "agency_owner", "agency_admin", "agency_staff"} or (payload.agency_slug and role != "customer"):
        agency_info = db.scalar(select(AgencyModel).where(AgencyModel.slug == payload.agency_slug)) if payload.agency_slug else None
        if not agency_info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Agency not found.",
            )
        agency_id = agency_info.id
    elif "tenant" in role or (tenant_info and role not in {"customer", "platform_owner", "platform_admin", "super_admin", "platform_staff"}):
        if not tenant_info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tenant not found.",
            )
        tenant_id = tenant_info.id
        role = payload.role or "tenant_admin"

    # Route CUSTOMER creation to Tenant MongoDB
    if role == "customer":
        if not tenant_info:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Tenant context is required to register a customer.",
            )
        from app.db.mongo import get_runtime_mongo_database, build_runtime_database_name
        from app.repositories import customer_repository

        settings = get_settings()
        tenant_db_name = tenant_info.mongo_db_name or build_runtime_database_name(settings, tenant_slug=tenant_info.slug)
        mongo_db = get_runtime_mongo_database(settings, database_name=tenant_db_name)
        customer_repository.ensure_customer_indexes(mongo_db)

        existing = customer_repository.find_customer_by_email(mongo_db, normalized_email, tenant_id=tenant_info.id)
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Customer with this email already exists.",
            )

        hashed_password = hash_password(payload.password)
        resolved_name = " ".join(part for part in [payload.first_name, payload.last_name] if part).strip()
        if not resolved_name:
            resolved_name = payload.name or payload.email.split("@", 1)[0]

        created_customer = customer_repository.create_customer(mongo_db, {
            "tenant_id": str(tenant_info.id),
            "email": normalized_email,
            "hashed_password": hashed_password,
            "name": resolved_name,
            "first_name": payload.first_name,
            "last_name": payload.last_name,
            "role": "customer",
            "status": "active",
            "addresses": [],
            "wishlist": [],
        })

        # Return a lightweight object compatible with SessionResponse
        class CustomerProxy:
            def __init__(self, c_doc, t_slug):
                self.id = str(c_doc.get("id"))
                self.email = c_doc.get("email")
                self.role = "customer"
                self.name = c_doc.get("name")
                self.first_name = c_doc.get("first_name")
                self.last_name = c_doc.get("last_name")
                self.tenant_id = str(t_slug)
                self.agency_id = None
                self.istenantowner = False
                self.addresses = c_doc.get("addresses", [])
                self.wishlist = c_doc.get("wishlist", [])
                self.created_at = c_doc.get("created_at")

        return CustomerProxy(created_customer, tenant_info.slug)

    # Route STAFF / ADMIN / CUSTOM ROLE creation to PostgreSQL
    existing_user = db.scalar(
        select(UserModel).where(func.lower(func.trim(UserModel.email)) == normalized_email)
    )

    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User with this email already exists.",
        )

    # ✅ Hash password
    hashed_password = hash_password(payload.password)

    # ✅ Create user
    new_user = UserModel(
        email=normalized_email,
        hashed_password=hashed_password,
        role=role,
    )

    if agency_id:
        new_user.agency_id = agency_id
    if tenant_id:
        new_user.tenant_id = tenant_id
    if payload.istenantowner:
        new_user.istenantowner = payload.istenantowner

    resolved_name = " ".join(part for part in [payload.first_name, payload.last_name] if part).strip()
    if not resolved_name:
        resolved_name = payload.name or normalized_email.split("@", 1)[0]
    new_user.name = resolved_name
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    
    role_id = db.scalar(select(RolesList).where(RolesList.role_name == role))
    if role_id:
        new_user_role = UserRoleAssignmentModel(
            user_id=new_user.id,
            role_id=role_id.id
        )
        db.add(new_user_role)
        db.commit()
    return new_user


def authenticate_user(
    db: Session,
    email: str,
    password: str,
) -> UserModel:
    normalized_email = normalize_identity_email(email)
    user = db.scalar(
        select(UserModel).where(func.lower(func.trim(UserModel.email)) == normalized_email)
    )
    if not user or not verify_password(password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )
    return user

def update_user(
    db: Session,
    update_payload: UpdateProfileRequest,
    changes: dict | None = None,
) -> UserModel:
    # ``changes`` (optional out-param) receives audit info; never password values.
    if changes is None:
        changes = {}
    changed_fields: list[str] = []
    # Find user by user_id
    user = db.get(UserModel, update_payload.id)
    if not user:
        user = db.scalar(select(UserModel).where(UserModel.email == update_payload.email))
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found.",
            )

    # Update user fields
    if update_payload.email:
        normalized_email = normalize_identity_email(update_payload.email)
        existing_user = db.scalar(
            select(UserModel).where(
                func.lower(func.trim(UserModel.email)) == normalized_email,
                UserModel.id != user.id,
            )
        )
        if existing_user:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User with this email already exists.",
            )
        if user.email != normalized_email:
            changes["old_email"] = user.email
            changes["new_email"] = normalized_email
            changed_fields.append("email")
        user.email = normalized_email

    if update_payload.first_name:
        if user.first_name != update_payload.first_name:
            changed_fields.append("first_name")
        user.first_name = update_payload.first_name

    if update_payload.last_name:
        if user.last_name != update_payload.last_name:
            changed_fields.append("last_name")
        user.last_name = update_payload.last_name

    if update_payload.name:
        if user.name != update_payload.name:
            changed_fields.append("name")
        user.name = update_payload.name

    if update_payload.addresses is not None:
        if user.addresses != update_payload.addresses:
            changed_fields.append("addresses")
        user.addresses = update_payload.addresses

    if update_payload.wishlist is not None:
        if user.wishlist != update_payload.wishlist:
            changed_fields.append("wishlist")
        user.wishlist = update_payload.wishlist

    if update_payload.password:
        user.hashed_password = hash_password(update_payload.password)
        changed_fields.append("password")

    changes["password_changed"] = "password" in changed_fields
    changes["email_changed"] = "email" in changed_fields
    changes["changed_fields"] = changed_fields

    db.commit()
    db.refresh(user)
    return user


def get_user_permissions(
    db: Session,
    user_id: str,
    tenant_id: str | None = None,
    agency_id: str | None = None,
) -> list[str]:
    """Resolve effective permissions for a user, scoped to the target business when selected."""
    if not user_id:
        return []
    # Skip Postgres lookup for MongoDB 24-character ObjectIds or customer IDs
    if len(str(user_id)) == 24:
        return []

    user = db.get(UserModel, str(user_id))
    if not user or str(user.role or "").lower() == "customer":
        return []

    from app.core.hotel_staff import staff_permissions
    from app.core.permissions import get_membership_permissions, get_permissions_by_user
    from app.db.models import ScopeMembershipModel, ScopeMembershipRoleModel
    from app.services.access_control import (
        AGENCY_ROLES,
        PLATFORM_READ_ROLES,
        business_permissions,
        permission_scope,
    )
    from app.services.agency_business_access import shared_role

    effective_role = str(user.role or "").strip().lower()
    raw_permissions = get_permissions_by_user(db, user)

    target_tenant_ref = tenant_id if tenant_id is not None else user.tenant_id
    if not target_tenant_ref or target_tenant_ref == "platform_control":
        return raw_permissions

    tenant = db.get(TenantModel, str(target_tenant_ref)) or db.scalar(
        select(TenantModel).where(TenantModel.slug == str(target_tenant_ref))
    )
    if not tenant or not tenant.mongo_db_name:
        return raw_permissions

    effective_agency_id = agency_id if agency_id is not None else user.agency_id
    grants = raw_permissions
    role_for_staff = effective_role

    if effective_role in AGENCY_ROLES and str(tenant.agency_id or "") != str(effective_agency_id or ""):
        delegated_role = shared_role(db, effective_agency_id, str(tenant.id))
        if delegated_role:
            role_for_staff = delegated_role
            grants = get_membership_permissions(db, [delegated_role], str(tenant.id))
        else:
            membership = db.scalar(
                select(ScopeMembershipModel).where(
                    ScopeMembershipModel.user_id == user.id,
                    ScopeMembershipModel.scope_type == "tenant",
                    ScopeMembershipModel.scope_id == str(tenant.id),
                    ScopeMembershipModel.status == "active",
                )
            )
            if membership is None:
                return []
            role_for_staff = "tenant_staff"
            grants = []
    elif effective_role not in PLATFORM_READ_ROLES | AGENCY_ROLES:
        membership = db.scalar(
            select(ScopeMembershipModel).where(
                ScopeMembershipModel.user_id == user.id,
                ScopeMembershipModel.scope_type == "tenant",
                ScopeMembershipModel.scope_id == str(tenant.id),
            )
        )
        if membership is not None:
            if membership.status != "active":
                return []
            scoped_roles = list(
                db.scalars(
                    select(ScopeMembershipRoleModel.role_name).where(
                        ScopeMembershipRoleModel.membership_id == membership.id,
                        ScopeMembershipRoleModel.status == "active",
                    )
                ).all()
            )
            if not scoped_roles:
                return []
            role_for_staff = sorted(scoped_roles)[0]
            grants = get_membership_permissions(db, scoped_roles, str(tenant.id))

    scoped_grants = staff_permissions(role_for_staff, grants, tenant.vertical_packs)
    filtered = business_permissions(db, tenant, scoped_grants)
    if effective_role in PLATFORM_READ_ROLES | AGENCY_ROLES:
        filtered.extend(p for p in grants if permission_scope(p).level == "platform")
    return sorted(set(filtered))


# def get_all_permissions(db: Session,role: str | None = None,agency_id: str | None = None,tenant_id: str | None = None):
#     query = (
#         db.query(
#             RolesList.id,
#             RolesList.role_name,
#             RolesList.tenant_id,
#             RolesList.agency_id,
#             PermissionsList.id,
#             PermissionsList.permission_name,
#             PermissionsList.description,
#             PermissionsList.visible_to,
#             RolePermissionsList.id,
#             RolePermissionsList.status
#         )
#         .select_from(RolePermissionsList)
#         .join(RolesList, RolesList.id == RolePermissionsList.role_id)
#         .join(PermissionsList, PermissionsList.id == RolePermissionsList.permission_id)
#     )

#     row = db.query(
#         PermissionsList.id,
#         PermissionsList.permission_name,
#         PermissionsList.description,
#         PermissionsList.visible_to,
#     ).select_from(PermissionsList).filter(
#         PermissionsList.visible_to.any(role)
#     ).all()
    
#     if row:
#         print("row ", row)
        
#     if agency_id:
#         query = query.filter(
#             RolesList.agency_id == agency_id,
#             PermissionsList.visible_to.any("agency"),
#         )
#     elif tenant_id and role not in ("platform_owner", "platform_admin"):
#         query = query.filter(
#             RolesList.tenant_id == tenant_id,
#             PermissionsList.visible_to.any("tenant"),
#         )
#     elif role in ("platform_owner", "platform_admin"):
#         query = query.filter(
#             PermissionsList.visible_to.any(role),
#         )

#     rows = query.all()

#     result = {}

#     permission_set = set()

#     for (
#         role_id,
#         role_name,
#         tenant_id,
#         agency_id,
#         permission_id,
#         permission_name,
#         permission_description,
#         visible_to,
#         role_permissions_id,
#         status
#     ) in rows:

#         if role_id not in result:
#             result[role_id] = {
#                 "role_id": role_id,
#                 "role_name": role_name,
#                 "tenant_id": tenant_id,
#                 "agency_id": agency_id,
#                 "permissions": [],
#             }
#         permission_set.add((permission_id, permission_name, permission_description,tuple(visible_to or [])))
#         result[role_id]["permissions"].append({
#             "permission_id": permission_id,
#             "permission_name": permission_name,
#             "description": permission_description,
#            "role_permissions_id": role_permissions_id,
#             "status": status
#         })

#     return {
#         "permissions": list(row),
#         "roles": list(result.values())
#     }


def get_all_permissions(
    db: Session,
    role: str | None = None,
    agency_id: str | None = None,
    tenant_id: str | None = None,
):
    query = (
        db.query(
            RolesList.id,
            RolesList.role_name,
            RolesList.tenant_id,
            RolesList.agency_id,
            PermissionsList.id,
            PermissionsList.permission_name,
            PermissionsList.description,
            PermissionsList.visible_to,
            RolePermissionsList.id,
            RolePermissionsList.status,
        )
        .select_from(RolePermissionsList)
        .join(RolesList, RolesList.id == RolePermissionsList.role_id)
        .join(PermissionsList, PermissionsList.id == RolePermissionsList.permission_id)
    )

    # Determine the visibility "lens" once, used for both queries below
    if tenant_id:
        visibility_lens = None  # business policy below is the assignable ceiling
    elif agency_id:
        visibility_lens = "agency"
    elif role in ("platform_owner", "platform_admin", "super_admin"):
        visibility_lens = role
    else:
        visibility_lens = None

    # Flat list of permissions visible to that lens (independent of role assignment)
    permissions_query = db.query(
        PermissionsList.id,
        PermissionsList.permission_name,
        PermissionsList.description,
        PermissionsList.visible_to,
    )
    if visibility_lens:
        permissions_query = permissions_query.filter(
            any_(PermissionsList.visible_to) == visibility_lens
        )
    permissionsss = permissions_query.all()

    # Apply the same lens to the role-grouped query. Shared templates are not
    # business assignments; listing them here exposes editable global grants.
    if tenant_id:
        query = query.filter(
            RolesList.tenant_id == tenant_id
        )
    elif agency_id:
        query = query.filter(
            or_(
                RolesList.agency_id == agency_id,
                (
                    (RolesList.agency_id == None)
                    & (RolesList.tenant_id == None)
                    & (RolesList.role_name == "staff")
                ),
            ),
            any_(PermissionsList.visible_to) == "agency",
        )
    elif role in ("platform_owner", "platform_admin", "super_admin"):
        query = query.filter(
            RolesList.tenant_id == None,
            RolesList.agency_id == None,
            any_(PermissionsList.visible_to) == role,
        )

    rows = query.all()

    result = {}

    for (
        role_id,
        role_name,
        r_tenant_id,
        r_agency_id,
        permission_id,
        permission_name,
        permission_description,
        visible_to,
        role_permissions_id,
        status,
    ) in rows:

        if role_id not in result:
            result[role_id] = {
                "role_id": role_id,
                "role_name": role_name,
                "tenant_id": r_tenant_id,
                "agency_id": r_agency_id,
                "permissions": [],
            }
        result[role_id]["permissions"].append({
            "permission_id": permission_id,
            "permission_name": permission_name,
            "description": permission_description,
            "role_permissions_id": role_permissions_id,
            "status": status,
        })

    if tenant_id:
        scoped_roles = (
            db.query(RolesList)
            .filter(
                RolesList.tenant_id == tenant_id
            )
            .all()
        )
        for r in scoped_roles:
            if r.id not in result:
                result[r.id] = {
                    "role_id": r.id,
                    "role_name": r.role_name,
                    "description": r.description or "",
                    "tenant_id": r.tenant_id,
                    "agency_id": r.agency_id,
                    "permissions": [],
                }

        # Keep strictly tenant-created roles
        scoped_ids = {r.id for r in scoped_roles}
        result = {k: v for k, v in result.items() if k in scoped_ids}
    elif agency_id:
        scoped_roles = (
            db.query(RolesList)
            .filter(
                or_(
                    (RolesList.agency_id == agency_id) & (RolesList.tenant_id == None),
                    (
                        (RolesList.agency_id == None)
                        & (RolesList.tenant_id == None)
                        & (RolesList.role_name == "staff")
                    ),
                )
            )
            .all()
        )
        for r in scoped_roles:
            if r.id not in result:
                result[r.id] = {
                    "role_id": r.id,
                    "role_name": r.role_name,
                    "description": r.description or "",
                    "tenant_id": r.tenant_id,
                    "agency_id": r.agency_id,
                    "permissions": [],
                }
    elif role in ("platform_owner", "platform_admin", "super_admin"):
        global_roles = (
            db.query(RolesList)
            .filter(RolesList.tenant_id == None, RolesList.agency_id == None)
            .all()
        )
        for r in global_roles:
            if r.id not in result:
                result[r.id] = {
                    "role_id": r.id,
                    "role_name": r.role_name,
                    "description": r.description or "",
                    "tenant_id": r.tenant_id,
                    "agency_id": r.agency_id,
                    "permissions": [],
                }

    if tenant_id:
        from app.db.models import TenantModel
        from app.services.access_control import business_permissions
        tenant = db.get(TenantModel, tenant_id)
        allowed = set(business_permissions(db, tenant, [p[1] for p in permissionsss]))
        permissionsss = [p for p in permissionsss if p[1] in allowed]
        for item in result.values():
            item['permissions'] = [p for p in item['permissions'] if p['permission_name'] in allowed and p['status'] == 'active']

    return {
        "permissions": [tuple(p) for p in permissionsss],
        "roles": list(result.values()),
    }

def get_all_user_count(db: Session,tenant_id: str | None = None,agency_id: str | None = None):
    if tenant_id:
        return db.query(UserModel).filter(UserModel.tenant_id == tenant_id).count()
    elif agency_id:
        return db.query(UserModel).filter(UserModel.agency_id == agency_id).count()
    else:
        return db.query(UserModel).count()


def create_user_from_guest_detail(db: Session, tenant_slug: str, tenant_db_name: str, session_id: str, payload_data: dict[str, Any]):
    shipping_address = payload_data.get("shippingAddress") or {}
    email = payload_data.get("email") or shipping_address.get("email", "")
    first_name = (
        payload_data.get("firstName")
        or payload_data.get("first_name")
        or shipping_address.get("firstName")
        or shipping_address.get("first_name", "")
    )
    last_name = (
        payload_data.get("lastName")
        or payload_data.get("last_name")
        or shipping_address.get("lastName")
        or shipping_address.get("last_name", "")
    )
    phone = payload_data.get("phone") or shipping_address.get("phone", "")

    tenant_info = db.scalar(select(TenantModel).where(TenantModel.slug == tenant_slug))
    if not tenant_info and tenant_db_name:
        tenant_info = db.scalar(select(TenantModel).where(TenantModel.mongo_db_name == tenant_db_name))

    if tenant_info:
        from app.db.mongo import get_runtime_mongo_database
        from app.repositories import customer_repository

        mongo_db = get_runtime_mongo_database(
            get_settings(), database_name=tenant_db_name or tenant_info.mongo_db_name
        )
        existing_customer = customer_repository.find_customer_by_email(
            mongo_db, email, tenant_id=str(tenant_info.id)
        )
        if not existing_customer:
            existing_customer = customer_repository.find_customer_by_email(
                mongo_db, email
            )
        if existing_customer:
            return SimpleNamespace(
                id=str(existing_customer.get("id") or existing_customer.get("_id")),
                email=existing_customer.get("email"),
                role="customer",
                first_name=existing_customer.get("first_name") or first_name,
                last_name=existing_customer.get("last_name") or last_name,
            )

    password = generate_password()
    resolved_name = " ".join(part for part in [first_name, last_name] if part).strip() or (email.split("@")[0] if email else "Customer")

    user_create_payload = RegisterRequest(
        email=email,
        first_name=first_name,
        last_name=last_name,
        name=resolved_name,
        password=password,
        phone=phone,
        tenant_slug=tenant_info.slug if tenant_info else tenant_slug,
        role="customer",
        istenantowner=False,
    )

    user = create_user(db, user_create_payload)
    return user
    
# Backward-compatible re-export (moved to app.core.permissions)
from app.core.permissions import get_permissions_by_role
