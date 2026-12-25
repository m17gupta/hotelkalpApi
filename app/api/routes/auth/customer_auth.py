from datetime import UTC, datetime, timedelta
import os
from typing import Any, Optional
from bson import ObjectId
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import SessionContext, create_access_token, get_current_session
from app.db.models import TenantModel
from app.db.mongo import build_runtime_database_name, get_runtime_mongo_database
from app.db.session import get_db_session
from app.repositories import customer_repository
from app.services.auth import hash_password, verify_password

router = APIRouter(prefix="/customer", tags=["auth - Customer Identity"])


class CustomerRegisterRequest(BaseModel):
    email: str = Field(...)
    password: str = Field(min_length=6)
    name: Optional[str] = None
    first_name: Optional[str] = Field(default=None, alias="firstName")
    last_name: Optional[str] = Field(default=None, alias="lastName")
    phone: Optional[str] = None
    tenant_slug: Optional[str] = None
    tenant_id: Optional[str] = None


class CustomerLoginRequest(BaseModel):
    email: str = Field(...)
    password: str
    tenant_slug: Optional[str] = None
    tenant_id: Optional[str] = None



class CustomerProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    first_name: Optional[str] = Field(default=None, alias="firstName")
    last_name: Optional[str] = Field(default=None, alias="lastName")
    phone: Optional[str] = None
    addresses: Optional[list[dict[str, Any]]] = None
    wishlist: Optional[list[str]] = None


def _resolve_tenant_context(
    db: Session,
    settings: Settings,
    tenant_slug: Optional[str] = None,
    tenant_id: Optional[str] = None,
    x_tenant_slug: Optional[str] = None,
    x_tenant_db: Optional[str] = None,
) -> tuple[str, str, str]:
    """Resolve (tenant_id, tenant_slug, mongo_db_name) from request parameters or headers."""
    target_slug = (tenant_slug or x_tenant_slug or "").strip()
    target_id = (tenant_id or "").strip()

    tenant: Optional[TenantModel] = None
    if target_slug and target_slug != "platform_control":
        tenant = db.scalar(select(TenantModel).where(TenantModel.slug == target_slug))
    elif target_id:
        tenant = db.get(TenantModel, target_id)

    if not tenant:
        if x_tenant_db:
            tenant = db.scalar(select(TenantModel).where(TenantModel.mongo_db_name == x_tenant_db))

    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant context required. Please provide tenant_slug or valid tenant headers.",
        )

    db_name = tenant.mongo_db_name or build_runtime_database_name(settings, tenant_slug=tenant.slug)
    return str(tenant.id), str(tenant.slug), db_name


def _serialize_customer_response(customer: dict[str, Any], tenant_slug: str) -> dict[str, Any]:
    return {
        "id": customer.get("id") or str(customer.get("_id", "")),
        "email": customer.get("email"),
        "role": "customer",
        "name": customer.get("name") or " ".join(filter(None, [customer.get("first_name"), customer.get("last_name")])),
        "first_name": customer.get("first_name"),
        "last_name": customer.get("last_name"),
        "phone": customer.get("phone"),
        "addresses": customer.get("addresses", []),
        "wishlist": customer.get("wishlist", []),
        "status": customer.get("status", "active"),
        "tenant_id": tenant_slug,
        "createdAt": customer.get("created_at") or customer.get("createdAt"),
        "isTenantOwner": False,
        "permissions": [],
    }


@router.post("/register", summary="Register a customer in Tenant MongoDB")
def customer_register(
    payload: CustomerRegisterRequest,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    x_tenant_slug: Optional[str] = Header(None, alias="x-tenant-slug"),
    x_tenant_db: Optional[str] = Header(None, alias="x-tenant-db"),
):
    tenant_id, tenant_slug, tenant_db_name = _resolve_tenant_context(
        db, settings, payload.tenant_slug, payload.tenant_id, x_tenant_slug, x_tenant_db
    )

    mongo_db = get_runtime_mongo_database(settings, database_name=tenant_db_name)
    customer_repository.ensure_customer_indexes(mongo_db)

    # Check for existing customer in this tenant
    existing = customer_repository.find_customer_by_email(mongo_db, payload.email, tenant_id=tenant_id)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A customer with this email already exists for this business.",
        )

    resolved_name = (payload.name or "").strip()
    if not resolved_name:
        resolved_name = " ".join(filter(None, [payload.first_name, payload.last_name])).strip()
    if not resolved_name:
        resolved_name = payload.email.split("@")[0]

    hashed = hash_password(payload.password)
    customer_data = {
        "tenant_id": tenant_id,
        "email": payload.email.lower().strip(),
        "hashed_password": hashed,
        "name": resolved_name,
        "first_name": payload.first_name,
        "last_name": payload.last_name,
        "phone": payload.phone,
        "role": "customer",
        "status": "active",
        "addresses": [],
        "wishlist": [],
    }

    created = customer_repository.create_customer(mongo_db, customer_data)
    customer_id = str(created.get("id"))

    # Issue JWT token
    token = create_access_token(
        id=customer_id,
        email=created["email"],
        tenant_id=tenant_id,
        role="customer",
        settings=settings,
    )

    # Set cookies
    is_secure = os.getenv("ENVIRONMENT", "").lower() in ["production", "staging"]
    cookie_keys = []
    if tenant_db_name:
        cookie_keys.extend([f"{tenant_db_name}_auth_token", f"auth_token_{tenant_db_name}"])
    cookie_keys.append("auth_token")

    for ck in cookie_keys:
        response.set_cookie(
            key=ck,
            value=token,
            httponly=False,
            secure=is_secure,
            samesite="none" if is_secure else "lax",
            max_age=1440 * 60,
            path="/",
        )

    session_payload = _serialize_customer_response(created, tenant_slug)
    if tenant_db_name:
        session_payload["dbname"] = tenant_db_name
        session_payload["db_name"] = tenant_db_name
        session_payload["dbName"] = tenant_db_name

    return {
        "success": True,
        "access_token": token,
        "dbname": tenant_db_name,
        "db_name": tenant_db_name,
        "dbName": tenant_db_name,
        "tenant_db": tenant_db_name,
        "expires_at": (datetime.now(tz=UTC) + timedelta(hours=8)).isoformat(),
        "session": session_payload,
        "customer": session_payload,
        "message": "Customer registered successfully.",
    }


@router.post("/login", summary="Authenticate a customer against Tenant MongoDB")
def customer_login(
    payload: CustomerLoginRequest,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    x_tenant_slug: Optional[str] = Header(None, alias="x-tenant-slug"),
    x_tenant_db: Optional[str] = Header(None, alias="x-tenant-db"),
):
    tenant_id, tenant_slug, tenant_db_name = _resolve_tenant_context(
        db, settings, payload.tenant_slug, payload.tenant_id, x_tenant_slug, x_tenant_db
    )

    mongo_db = get_runtime_mongo_database(settings, database_name=tenant_db_name)
    customer = customer_repository.find_customer_by_email(mongo_db, payload.email, tenant_id=tenant_id)
    if not customer:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not verify_password(payload.password, customer.get("hashed_password", "")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if customer.get("status") == "disabled":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This customer account has been suspended or deactivated.",
        )

    customer_id = str(customer.get("id"))
    token = create_access_token(
        id=customer_id,
        email=customer["email"],
        tenant_id=tenant_id,
        role="customer",
        settings=settings,
    )

    # Set cookies
    is_secure = os.getenv("ENVIRONMENT", "").lower() in ["production", "staging"]
    cookie_keys = []
    if tenant_db_name:
        cookie_keys.extend([f"{tenant_db_name}_auth_token", f"auth_token_{tenant_db_name}"])
    cookie_keys.append("auth_token")

    for ck in cookie_keys:
        response.set_cookie(
            key=ck,
            value=token,
            httponly=False,
            secure=is_secure,
            samesite="none" if is_secure else "lax",
            max_age=1440 * 60,
            path="/",
        )

    session_payload = _serialize_customer_response(customer, tenant_slug)
    if tenant_db_name:
        session_payload["dbname"] = tenant_db_name
        session_payload["db_name"] = tenant_db_name
        session_payload["dbName"] = tenant_db_name

    return {
        "success": True,
        "access_token": token,
        "dbname": tenant_db_name,
        "db_name": tenant_db_name,
        "dbName": tenant_db_name,
        "tenant_db": tenant_db_name,
        "expires_at": (datetime.now(tz=UTC) + timedelta(hours=8)).isoformat(),
        "session": session_payload,
        "customer": session_payload,
        "permissions": [],
    }


@router.get("/me", summary="Get authenticated customer profile from Tenant MongoDB")
def customer_me(
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db_session),
):
    if not session.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    # Resolve tenant database
    tenant_db_name = session.tenant_db_name
    if not tenant_db_name and session.tenant_id and session.tenant_id != "platform_control":
        tenant = db.get(TenantModel, session.tenant_id)
        if tenant:
            tenant_db_name = tenant.mongo_db_name or build_runtime_database_name(settings, tenant_slug=tenant.slug)

    if not tenant_db_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant database context is missing.",
        )

    mongo_db = get_runtime_mongo_database(settings, database_name=tenant_db_name)
    customer = customer_repository.find_customer_by_id(mongo_db, session.user_id)
    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found.",
        )

    return _serialize_customer_response(customer, session.tenant_slug or session.tenant_id or "")


@router.patch("/profile", summary="Update customer profile in Tenant MongoDB")
def customer_update_profile(
    payload: CustomerProfileUpdateRequest,
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db_session),
):
    if not session.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    tenant_db_name = session.tenant_db_name
    if not tenant_db_name and session.tenant_id and session.tenant_id != "platform_control":
        tenant = db.get(TenantModel, session.tenant_id)
        if tenant:
            tenant_db_name = tenant.mongo_db_name or build_runtime_database_name(settings, tenant_slug=tenant.slug)

    if not tenant_db_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant database context is missing.",
        )

    mongo_db = get_runtime_mongo_database(settings, database_name=tenant_db_name)
    update_data = payload.model_dump(exclude_unset=True)
    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No fields provided to update.",
        )

    updated = customer_repository.update_customer(mongo_db, session.user_id, update_data)
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found.",
        )

    return {
        "success": True,
        "message": "Customer profile updated successfully.",
        "customer": _serialize_customer_response(updated, session.tenant_slug or session.tenant_id or ""),
    }


@router.put("/wishlist/{product_id}", summary="Add a product to the customer wishlist")
def customer_wishlist_add(
    product_id: str,
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
):
    if not session.user_id or session.role != "customer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Customer authentication required.")
    if not session.tenant_db_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tenant database context is missing.")
    mongo_db = get_runtime_mongo_database(settings, database_name=session.tenant_db_name)
    product_filter: dict[str, Any] = {"_id": product_id}
    try:
        product_filter = {"$or": [{"_id": product_id}, {"_id": ObjectId(product_id)}]}
    except Exception:
        pass
    if not mongo_db["commerce_products"].find_one(product_filter):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found.")
    updated = customer_repository.update_customer_wishlist(
        mongo_db, session.user_id, product_id, add=True
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found.")
    return {
        "success": True,
        "customer": _serialize_customer_response(updated, session.tenant_slug or session.tenant_id or ""),
    }


@router.delete("/wishlist/{product_id}", summary="Remove a product from the customer wishlist")
def customer_wishlist_remove(
    product_id: str,
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
):
    if not session.user_id or session.role != "customer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Customer authentication required.")
    if not session.tenant_db_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tenant database context is missing.")
    mongo_db = get_runtime_mongo_database(settings, database_name=session.tenant_db_name)
    updated = customer_repository.update_customer_wishlist(
        mongo_db, session.user_id, product_id, add=False
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found.")
    return {
        "success": True,
        "customer": _serialize_customer_response(updated, session.tenant_slug or session.tenant_id or ""),
    }


@router.post("/logout", summary="Log out customer and clear cookies")
def customer_logout(
    response: Response,
    session: SessionContext = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
):
    is_secure = os.getenv("ENVIRONMENT", "").lower() in ["production", "staging"]
    keys = ["auth_token"]
    if session.tenant_db_name:
        keys.extend([f"{session.tenant_db_name}_auth_token", f"auth_token_{session.tenant_db_name}"])
    for k in keys:
        response.delete_cookie(key=k, httponly=False, secure=is_secure, samesite="none" if is_secure else "lax", path="/")
    return {
        "success": True,
        "message": "Logged out successfully.",
    }
