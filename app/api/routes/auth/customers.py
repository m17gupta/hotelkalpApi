import csv
import io
import uuid
from typing import Any, Optional
from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File, Query
from pymongo.errors import PyMongoError
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.models import TenantModel, UserModel
from app.db.mongo import build_runtime_database_name, get_runtime_mongo_database
from app.db.session import get_db_session
from app.core.config import get_settings
from app.repositories import customer_repository
from app.services.auth import hash_password

router = APIRouter(tags=["auth - Customers"])


def _resolve_tenant_db(db: Session, session: SessionContext, tenant_id: str) -> tuple[TenantModel, str]:
    tenant = db.get(TenantModel, tenant_id)
    if not tenant:
        tenant = db.scalar(select(TenantModel).where(TenantModel.slug == str(tenant_id)))
    if not tenant:
        tenant = db.scalar(select(TenantModel))
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found.",
        )
    settings = get_settings()
    tenant_db_name = tenant.mongo_db_name or build_runtime_database_name(settings, tenant_slug=tenant.slug)
    return tenant, tenant_db_name


@router.get("/customers/{tenant_id}", summary="List customers for a tenant from Tenant MongoDB")
def get_customers(
    tenant_id: str,
    session: SessionContext = Depends(require_permission("commerce.customers.read")),
    db: Session = Depends(get_db_session),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
):
    if session.role in ("platform_owner", "platform_admin", "super_admin"):
        pass
    elif not tenant_id or (str(tenant_id) != str(session.tenant_id) and str(tenant_id) != str(session.tenant_slug)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not authorized to access this resource.",
        )

    tenant, tenant_db_name = _resolve_tenant_db(db, session, tenant_id)
    settings = get_settings()
    mongo_db = get_runtime_mongo_database(settings, database_name=tenant_db_name)
    customer_repository.ensure_customer_indexes(mongo_db)

    actual_page = page if isinstance(page, int) else 1
    actual_limit = limit if isinstance(limit, int) else 50
    skip = (actual_page - 1) * actual_limit
    customers, total = customer_repository.list_customers(
        mongo_db, tenant_id=str(tenant.id), skip=skip, limit=actual_limit, search=search
    )

    customer_ids = [str(c["id"]) for c in customers if c.get("id")]
    commerce_by_customer: dict[str, dict[str, Any]] = {}
    if customer_ids:
        pipeline = [
            {"$match": {"customer_id": {"$in": customer_ids}}},
            {
                "$group": {
                    "_id": "$customer_id",
                    "ordersCount": {"$sum": 1},
                    "totalMinor": {"$sum": {"$ifNull": ["$total_minor", 0]}},
                    "lastActive": {
                        "$max": {
                            "$ifNull": [
                                "$updatedAt",
                                {"$ifNull": ["$createdAt", "$created_at"]},
                            ]
                        }
                    },
                }
            },
        ]
        try:
            commerce_by_customer = {
                str(row["_id"]): row
                for row in mongo_db["commerce_orders"].aggregate(pipeline)
            }
        except PyMongoError:
            commerce_by_customer = {}

    serialized = []
    for c in customers:
        cid = str(c.get("id"))
        evidence = commerce_by_customer.get(cid, {})
        total_minor = int(evidence.get("totalMinor") or 0)
        orders_count = int(evidence.get("ordersCount") or 0)
        total_spend = total_minor / 100

        first_name = c.get("first_name") or ""
        last_name = c.get("last_name") or ""
        name = c.get("name") or " ".join(filter(None, [first_name, last_name])) or (c.get("email", "").split("@")[0])

        serialized.append({
            "id": cid,
            "email": c.get("email"),
            "role": "customer",
            "name": name,
            "first_name": first_name,
            "last_name": last_name,
            "phone": c.get("phone"),
            "tenant_id": str(tenant.slug),
            "agency_id": str(tenant.agency_id) if tenant.agency_id else None,
            "isTenantOwner": False,
            "addresses": c.get("addresses", []),
            "wishlist": c.get("wishlist", []),
            "status": "VIP" if total_minor >= 2_500_000 else (c.get("status") or "Active"),
            "ordersCount": orders_count,
            "totalSpend": total_spend,
            "total_spent": total_spend,
            "currency": "INR",
            "lastActive": evidence.get("lastActive") or c.get("updated_at") or c.get("created_at"),
            "createdAt": c.get("created_at") or c.get("createdAt"),
            "permissions": [],
        })

    return {
        "success": True,
        "data": serialized,
        "total": total,
        "page": actual_page,
        "limit": actual_limit,
    }


@router.delete("/customers/{customer_id}", summary="Delete a customer from Tenant MongoDB")
def delete_customer(
    customer_id: str,
    session: SessionContext = Depends(require_permission("commerce.customers.manage")),
    db: Session = Depends(get_db_session),
):
    tenant_target_id = str(session.tenant_id or "platform_control")
    tenant, tenant_db_name = _resolve_tenant_db(db, session, tenant_target_id)
    settings = get_settings()
    mongo_db = get_runtime_mongo_database(settings, database_name=tenant_db_name)

    deleted = customer_repository.delete_customer(mongo_db, customer_id)

    # Clean up legacy Postgres record if still present
    legacy_user = db.get(UserModel, customer_id)
    if legacy_user:
        db.delete(legacy_user)
        db.commit()

    if not deleted and not legacy_user:
        raise HTTPException(status_code=404, detail="Customer not found")

    return {"success": True, "message": "Customer deleted successfully from tenant store."}


@router.post("/customers/{tenant_id}/import", summary="Import customers directly into Tenant MongoDB")
async def import_customers(
    tenant_id: str,
    file: UploadFile = File(...),
    session: SessionContext = Depends(require_permission("commerce.customers.manage")),
    db: Session = Depends(get_db_session),
):
    if session.role in ("platform_owner", "platform_admin", "super_admin"):
        pass
    elif not tenant_id or (str(tenant_id) != str(session.tenant_id) and str(tenant_id) != str(session.tenant_slug)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not authorized to access this resource.",
        )

    tenant, tenant_db_name = _resolve_tenant_db(db, session, tenant_id)
    settings = get_settings()
    mongo_db = get_runtime_mongo_database(settings, database_name=tenant_db_name)
    customer_repository.ensure_customer_indexes(mongo_db)
    resolved_tenant_id = str(tenant.id)

    content = await file.read()
    decoded = content.decode("utf-8", errors="ignore")

    delimiter = "\t"
    first_line = decoded.splitlines()[0] if decoded else ""
    if "," in first_line and (first_line.count(",") > first_line.count("\t")):
        delimiter = ","

    reader = csv.DictReader(io.StringIO(decoded), delimiter=delimiter)

    imported_count = 0
    skipped_count = 0
    errors = []

    for idx, row in enumerate(reader):
        clean_row = {str(k).strip(): str(v).strip() if v else "" for k, v in row.items() if k}

        email = clean_row.get("user_email") or clean_row.get("billing_email") or clean_row.get("user_login")
        if not email or "@" not in email:
            errors.append(f"Row {idx+1}: Missing or invalid email.")
            continue

        email = email.lower().strip()

        # Check duplicate in tenant MongoDB
        existing = customer_repository.find_customer_by_email(mongo_db, email, tenant_id=resolved_tenant_id)
        if existing:
            skipped_count += 1
            continue

        user_pass = clean_row.get("user_pass") or ""
        if user_pass.startswith("$wp$2y$"):
            user_pass = user_pass.replace("$wp$2y$", "$2y$", 1)
        elif not user_pass:
            from app.core.passwords import generate_password
            user_pass = hash_password(generate_password())
        else:
            user_pass = hash_password(user_pass)

        display_name = clean_row.get("display_name") or clean_row.get("user_nicename")
        first_name = clean_row.get("first_name") or clean_row.get("billing_first_name") or clean_row.get("shipping_first_name") or ""
        last_name = clean_row.get("last_name") or clean_row.get("billing_last_name") or clean_row.get("shipping_last_name") or ""

        if not display_name:
            parts = [first_name, last_name]
            display_name = " ".join(p for p in parts if p).strip()
        if not display_name:
            display_name = clean_row.get("user_login") or email.split("@")[0]

        addresses = []
        b_street = clean_row.get("billing_address_1") or ""
        b_city = clean_row.get("billing_city") or ""
        if b_street or b_city:
            addresses.append({
                "label": "Billing",
                "firstName": clean_row.get("billing_first_name") or first_name,
                "lastName": clean_row.get("billing_last_name") or last_name,
                "phone": clean_row.get("billing_phone") or "",
                "street": b_street,
                "addressLine2": clean_row.get("billing_address_2") or "",
                "city": b_city,
                "state": clean_row.get("billing_state") or "",
                "zipCode": clean_row.get("billing_postcode") or "",
                "country": clean_row.get("billing_country") or "",
                "isDefault": True,
                "id": str(uuid.uuid4()),
            })

        s_street = clean_row.get("shipping_address_1") or ""
        s_city = clean_row.get("shipping_city") or ""
        if s_street or s_city:
            addresses.append({
                "label": "Shipping",
                "firstName": clean_row.get("shipping_first_name") or first_name,
                "lastName": clean_row.get("shipping_last_name") or last_name,
                "phone": clean_row.get("shipping_phone") or "",
                "street": s_street,
                "addressLine2": clean_row.get("shipping_address_2") or "",
                "city": s_city,
                "state": clean_row.get("shipping_state") or "",
                "zipCode": clean_row.get("shipping_postcode") or "",
                "country": clean_row.get("shipping_country") or "",
                "isDefault": False,
                "id": str(uuid.uuid4()),
            })

        try:
            customer_data = {
                "tenant_id": resolved_tenant_id,
                "email": email,
                "hashed_password": user_pass,
                "name": display_name,
                "first_name": first_name,
                "last_name": last_name,
                "phone": clean_row.get("billing_phone") or clean_row.get("shipping_phone") or clean_row.get("phone") or "",
                "role": "customer",
                "status": "active",
                "addresses": addresses,
                "wishlist": [],
            }
            customer_repository.create_customer(mongo_db, customer_data)
            imported_count += 1
        except Exception as e:
            errors.append(f"Row {idx+1} ({email}): {str(e)}")

    return {
        "success": True,
        "imported": imported_count,
        "skipped": skipped_count,
        "errors": errors[:20],
        "message": f"Successfully imported {imported_count} customers into tenant MongoDB.",
    }
