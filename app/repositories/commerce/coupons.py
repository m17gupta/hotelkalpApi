from typing import Any
from datetime import datetime, UTC
import re
from bson import ObjectId
from sqlalchemy.orm import Session

from app.db.mongo import get_runtime_motor_database
from app.core.config import get_settings
from app.services.errors import NotFoundError, ValidationError


def _to_object_id(val: Any) -> ObjectId | str:
    if isinstance(val, ObjectId):
        return val
    try:
        return ObjectId(str(val))
    except Exception:
        return str(val)


def _json_safe(value: Any) -> Any:
    from datetime import date, datetime
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


def _coupon_filter(coupon_id: str) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = [
        {"_id": str(coupon_id)},
        {"code": str(coupon_id).strip().upper()},
    ]
    try:
        candidates.append({"_id": ObjectId(str(coupon_id))})
    except Exception:
        pass
    return {"$or": candidates}


async def list_coupons(
    db: Session,
    *,
    tenant_slug: str,
    db_name: str,
    search: str | None = None,
    status: str | None = None,
    discount_type: str | None = None,
    page: int = 1,
    per_page: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    filters: dict[str, Any] = {}

    if status and status != "all":
        filters["status"] = status
    if discount_type and discount_type != "all":
        filters["discount_type"] = discount_type

    if search and search.strip():
        pattern = re.escape(search.strip())
        search_filter = {
            "$or": [
                {"code": {"$regex": pattern, "$options": "i"}},
                {"description": {"$regex": pattern, "$options": "i"}},
                {"discount_type": {"$regex": pattern, "$options": "i"}},
            ]
        }
        if filters:
            filters = {"$and": [filters, search_filter]}
        else:
            filters = search_filter

    total = await mongo_db["commerce_coupons"].count_documents(filters)
    cursor = (
        mongo_db["commerce_coupons"]
        .find(filters)
        .sort("createdAt", -1)
        .skip((page - 1) * per_page)
        .limit(per_page)
    )
    items = await cursor.to_list(length=per_page)

    now = datetime.now(UTC)
    public_items = []
    for item in items:
        # Dynamic expiry check for display
        expires_at = item.get("expires_at")
        if expires_at and isinstance(expires_at, str):
            try:
                expires_at = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            except Exception:
                pass
        if isinstance(expires_at, datetime):
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if now > expires_at and item.get("status") == "active":
                item["status"] = "expired"

        max_uses = item.get("max_total_uses")
        if max_uses and int(item.get("used_count", 0)) >= int(max_uses) and item.get("status") == "active":
            item["status"] = "expired"

        public = _json_safe(item)
        public["id"] = str(public.pop("_id"))
        public_items.append(public)

    return public_items, total


async def get_coupon(db_name: str, coupon_id_or_code: str) -> dict[str, Any] | None:
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await mongo_db["commerce_coupons"].find_one(_coupon_filter(coupon_id_or_code))
    if not doc:
        return None
    public = _json_safe(doc)
    public["id"] = str(public.pop("_id"))
    return public


async def create_coupon(
    db: Session,
    *,
    tenant_slug: str,
    db_name: str,
    actor_user_id: str | None = None,
    **data: Any,
) -> dict[str, Any]:
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    code = str(data.get("code") or "").strip().upper()
    if not code:
        raise ValidationError("Coupon code is required.")

    from app.services.business_discounts import find as shared_coupon
    if await shared_coupon(db_name,code):raise ValidationError("This code is managed in Business coupons.")
    existing = await mongo_db["commerce_coupons"].find_one({"code": code})
    if existing:
        raise ValidationError(f"Coupon code '{code}' already exists.")

    discount_type = str(data.get("discount_type") or "percentage").lower()
    discount_val = float(data.get("discount_value") or 0)
    discount_minor = data.get("discount_value_minor")
    if discount_minor is None and discount_type in {"fixed", "flat"}:
        discount_minor = int(round(discount_val * 100))

    now = datetime.now(UTC)
    starts_at = data.get("starts_at") or now
    expires_at = data.get("expires_at")

    doc: dict[str, Any] = {
        "_id": ObjectId(),
        "code": code,
        "description": data.get("description") or "",
        "discount_type": discount_type,
        "discount_value": discount_val,
        "discount_value_minor": discount_minor,
        "minimum_subtotal_minor": int(data.get("minimum_subtotal_minor") or 0),
        "maximum_discount_minor": data.get("maximum_discount_minor"),
        "applicable_category_ids": data.get("applicable_category_ids") or [],
        "applicable_variant_ids": data.get("applicable_variant_ids") or [],
        "applicable_product_ids": data.get("applicable_product_ids") or [],
        "excluded_product_ids": data.get("excluded_product_ids") or [],
        "currency": str(data.get("currency") or "INR").upper(),
        "starts_at": starts_at,
        "expires_at": expires_at,
        "max_total_uses": data.get("max_total_uses"),
        "used_count": int(data.get("used_count") or 0),
        "max_uses_per_user": int(data.get("max_uses_per_user") or 1),
        "new_users_only": bool(data.get("new_users_only")),
        "first_order_only": bool(data.get("first_order_only")),
        "user_ids": data.get("user_ids") or [],
        "status": str(data.get("status") or "active").lower(),
        "createdBy": actor_user_id,
        "createdAt": now,
        "updatedAt": now,
    }

    result = await mongo_db["commerce_coupons"].insert_one(doc)
    doc["id"] = str(result.inserted_id)
    return _json_safe(doc)


async def update_coupon(
    db_name: str,
    *,
    coupon_id: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    existing = await mongo_db["commerce_coupons"].find_one(_coupon_filter(coupon_id))
    if not existing:
        raise NotFoundError(f"Coupon '{coupon_id}' not found.")

    update_fields: dict[str, Any] = {"updatedAt": datetime.now(UTC)}

    if "code" in data and data["code"]:
        new_code = str(data["code"]).strip().upper()
        if new_code != existing.get("code"):
            duplicate = await mongo_db["commerce_coupons"].find_one({"code": new_code, "_id": {"$ne": existing["_id"]}})
            if duplicate:
                raise ValidationError(f"Coupon code '{new_code}' already in use.")
            update_fields["code"] = new_code

    for key in (
        "description", "discount_type", "minimum_subtotal_minor",
        "maximum_discount_minor", "applicable_category_ids", "applicable_variant_ids",
        "applicable_product_ids", "excluded_product_ids", "currency",
        "starts_at", "expires_at", "max_total_uses", "max_uses_per_user",
        "new_users_only", "first_order_only", "user_ids", "status"
    ):
        if key in data and data[key] is not None:
            update_fields[key] = data[key]

    if "discount_value" in data and data["discount_value"] is not None:
        val = float(data["discount_value"])
        update_fields["discount_value"] = val
        dtype = data.get("discount_type") or existing.get("discount_type") or "percentage"
        if dtype in {"fixed", "flat"}:
            update_fields["discount_value_minor"] = int(round(val * 100))

    await mongo_db["commerce_coupons"].update_one(
        {"_id": existing["_id"]},
        {"$set": update_fields}
    )

    updated = await mongo_db["commerce_coupons"].find_one({"_id": existing["_id"]})
    public = _json_safe(updated)
    public["id"] = str(public.pop("_id"))
    return public


async def delete_coupon(db_name: str, *, coupon_id: str) -> bool:
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    result = await mongo_db["commerce_coupons"].delete_one(_coupon_filter(coupon_id))
    return result.deleted_count > 0


async def validate_coupon(
    db_name: str,
    *,
    code: str,
    subtotal_minor: int | None = None,
    subtotal: float | None = None,
    items: list[dict[str, Any]] | None = None,
    customer_email: str | None = None,
    user_id: str | None = None,
    currency: str = "INR",
) -> dict[str, Any]:
    """
    Industry-standard validation and discount calculation engine.
    Calculates eligible discount, checks usage limits, min order, expiry, and customer eligibility.
    """
    clean_code = str(code or "").strip().upper()
    if not clean_code:
        return {"valid": False, "message": "Please enter a coupon code."}
    from app.services import business_discounts
    business_discounts.require(db_name,legacy=True)
    shared=await business_discounts.coupon(db_name,clean_code,'commerce',int(subtotal_minor if subtotal_minor is not None else round((subtotal or 0)*100)),currency)
    if shared:return {'valid':True,'code':shared['code'],'discount_minor':shared['amountMinor'],'discount_amount':shared['amount'],
        'discount_type':'fixed','discount_value':shared['amount'],'free_shipping':False,'message':'Coupon applied.','coupon':shared}

    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    coupon = await mongo_db["commerce_coupons"].find_one({"code": clean_code})
    if not coupon:
        return {"valid": False, "message": f"Coupon code '{clean_code}' is invalid."}

    # Status check
    if str(coupon.get("status", "active")).lower() != "active":
        return {"valid": False, "message": f"Coupon '{clean_code}' is inactive or has been disabled."}

    now = datetime.now(UTC)

    # Date validity
    starts_at = coupon.get("starts_at")
    if starts_at:
        if isinstance(starts_at, str):
            try:
                starts_at = datetime.fromisoformat(starts_at.replace("Z", "+00:00"))
            except Exception:
                pass
        if isinstance(starts_at, datetime):
            if starts_at.tzinfo is None:
                starts_at = starts_at.replace(tzinfo=UTC)
            if now < starts_at:
                return {"valid": False, "message": f"Coupon '{clean_code}' is not active yet."}

    expires_at = coupon.get("expires_at")
    if expires_at:
        if isinstance(expires_at, str):
            try:
                expires_at = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            except Exception:
                pass
        if isinstance(expires_at, datetime):
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if now > expires_at:
                return {"valid": False, "message": f"Coupon '{clean_code}' has expired."}

    # Total usage limit
    max_total = coupon.get("max_total_uses")
    if max_total is not None and int(coupon.get("used_count", 0)) >= int(max_total):
        return {"valid": False, "message": f"Coupon '{clean_code}' usage limit has been reached."}

    # Customer per-user usage check
    identity = str(user_id or customer_email or "").strip().lower()
    if identity:
        coupon_id_str = str(coupon["_id"])
        usage_key = f"{coupon_id_str}:{identity}"
        usage_doc = await mongo_db["commerce_coupon_usage"].find_one({"_id": usage_key})
        max_per_user = int(coupon.get("max_uses_per_user", 1))
        if usage_doc and int(usage_doc.get("usedCount", 0)) >= max_per_user:
            return {"valid": False, "message": f"You have already reached the maximum usage limit for coupon '{clean_code}'."}

    # First order / new user restriction
    if coupon.get("new_users_only") or coupon.get("first_order_only"):
        if identity:
            prev_order = await mongo_db["commerce_orders"].find_one({
                "$or": [{"user_id": user_id}, {"email": customer_email}] if user_id and customer_email else [{"email": identity}],
                "status": {"$ne": "cancelled"},
            })
            if prev_order:
                return {"valid": False, "message": f"Coupon '{clean_code}' is valid only for first-time orders."}

    # User targeting restriction
    allowed_users = {str(u).lower() for u in (coupon.get("user_ids") or [])}
    if allowed_users and identity not in allowed_users:
        return {"valid": False, "message": f"Coupon '{clean_code}' is not applicable to your account."}

    # Discount Kind
    kind = str(coupon.get("discount_type") or "percentage").lower()
    val = float(coupon.get("discount_value") or 0)

    # Currency check & Multi-Currency conversion
    coupon_cur = str(coupon.get("currency") or "").upper()
    rate = 1.0
    if coupon_cur and coupon_cur != currency.upper():
        if kind in {"percentage", "percent", "free_shipping"}:
            # Percentage discounts and free shipping apply universally across currencies
            pass
        else:
            bp = await mongo_db["business_blueprints_v2"].find_one({})
            rates = (bp or {}).get("localization", {}).get("exchangeRates", {})
            c_rate = float(rates.get(coupon_cur, 1.0))
            target_rate = float(rates.get(currency.upper(), 1.0))
            if c_rate > 0 and target_rate > 0:
                rate = target_rate / c_rate
            else:
                return {"valid": False, "message": f"Coupon '{clean_code}' is only valid for {coupon_cur} orders."}

    curr_symbol = "$" if currency.upper() == "USD" else ("₹" if currency.upper() == "INR" else f"{currency.upper()} ")

    # Subtotal resolution
    if subtotal_minor is None:
        if subtotal is not None:
            subtotal_minor = int(round(float(subtotal) * 100))
        elif items:
            subtotal_minor = sum(int(item.get("unitPriceMinor") or (float(item.get("price") or 0) * 100)) * int(item.get("quantity", 1)) for item in items)
        else:
            subtotal_minor = 0

    # Minimum order value check (converted with rate if applicable)
    min_order_minor = int(round(int(coupon.get("minimum_subtotal_minor", 0)) * rate))
    if subtotal_minor < min_order_minor:
        min_order_curr = round(min_order_minor / 100, 2)
        return {
            "valid": False,
            "message": f"Cart subtotal ({curr_symbol}{round(subtotal_minor/100, 2):.2f}) is below the minimum order of {curr_symbol}{min_order_curr:.2f} required for this coupon.",
            "min_required_amount": min_order_curr,
        }

    # Item applicability
    raw_items = items or []
    applicable_categories = set(coupon.get("applicable_category_ids") or [])
    applicable_products = set(coupon.get("applicable_product_ids") or [])
    applicable_variants = set(coupon.get("applicable_variant_ids") or [])
    excluded_products = set(coupon.get("excluded_product_ids") or [])

    has_item_constraints = bool(applicable_categories or applicable_products or applicable_variants)

    if raw_items and has_item_constraints:
        eligible_items = [
            item for item in raw_items
            if str(item.get("productId") or "") not in excluded_products
            and (
                str(item.get("productId") or "") in applicable_products
                or str(item.get("variantId") or "") in applicable_variants
                or bool(set(item.get("categoryIds") or []) & applicable_categories)
            )
        ]
        if not eligible_items:
            return {"valid": False, "message": f"Coupon '{clean_code}' is not applicable to the products currently in your cart."}
        eligible_minor = sum(int(item.get("unitPriceMinor") or (float(item.get("price") or 0) * 100)) * int(item.get("quantity", 1)) for item in eligible_items)
    else:
        eligible_minor = subtotal_minor

    # Discount Calculation
    discount_minor = 0
    free_shipping = False

    if kind in {"percentage", "percent"}:
        discount_minor = int(round(eligible_minor * val / 100.0))
        max_discount = coupon.get("maximum_discount_minor")
        if max_discount is not None:
            max_disc_converted = int(round(int(max_discount) * rate))
            if discount_minor > max_disc_converted:
                discount_minor = max_disc_converted
    elif kind == "free_shipping":
        free_shipping = True
        discount_minor = 0
    else:
        # Fixed discount
        if coupon.get("discount_value_minor") is not None:
            discount_minor = int(round(int(coupon["discount_value_minor"]) * rate))
        elif val > 0:
            discount_minor = int(round(val * 100 * rate))
        else:
            discount_minor = 0

    discount_minor = min(max(0, discount_minor), subtotal_minor)
    discount_amount = round(discount_minor / 100, 2)

    public_coupon = _json_safe(coupon)
    public_coupon["id"] = str(public_coupon.pop("_id"))

    summary_msg = (
        "Free shipping applied!"
        if free_shipping
        else f"Coupon '{clean_code}' applied: {curr_symbol}{discount_amount:.2f} saved!"
        if kind != "percentage"
        else f"Coupon '{clean_code}' applied: {val:g}% off ({curr_symbol}{discount_amount:.2f} saved)!"
    )

    return {
        "valid": True,
        "code": clean_code,
        "discount_type": kind,
        "discount_value": val,
        "discount_minor": discount_minor,
        "discount_amount": discount_amount,
        "free_shipping": free_shipping,
        "message": summary_msg,
        "coupon": public_coupon,
    }


async def list_available_coupons(
    db_name: str,
    *,
    user_id: str | None = None,
    customer_email: str | None = None,
) -> list[dict[str, Any]]:
    """
    List currently active, non-expired, and non-exhausted coupons for storefront display.
    Filters out coupons that are targeted to other specific users.
    """
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    now = datetime.now(UTC)
    filters: dict[str, Any] = {
        "status": "active",
        "$or": [
            {"starts_at": None},
            {"starts_at": {"$lte": now}},
        ],
        "$and": [
            {
                "$or": [
                    {"expires_at": None},
                    {"expires_at": {"$gt": now}},
                ]
            }
        ],
    }

    cursor = mongo_db["commerce_coupons"].find(filters).sort("createdAt", -1).limit(20)
    docs = await cursor.to_list(length=20)
    results: list[dict[str, Any]] = []
    identity = str(user_id or customer_email or "").strip().lower()

    for doc in docs:
        # Check total usage limit
        max_uses = doc.get("max_total_uses")
        if max_uses is not None and int(doc.get("used_count", 0)) >= int(max_uses):
            continue

        # Check user-targeting restriction
        allowed_users = [str(u).lower() for u in (doc.get("user_ids") or [])]
        if allowed_users:
            if not identity or identity not in allowed_users:
                continue

        item = _json_safe(doc)
        item["id"] = str(item.pop("_id"))
        results.append(item)

    return results

