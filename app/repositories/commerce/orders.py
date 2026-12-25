import asyncio
from typing import Any
import json
import re
from datetime import datetime
from uuid import uuid4

from bson import ObjectId
from pymongo import ReturnDocument
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.orders import CommerceOrder, CommerceOrderLine
from app.services.errors import NotFoundError, ValidationError


def _json_safe(value: Any) -> Any:
    from datetime import date, datetime
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


def _order_filter(order_id: str) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = [
        {"_id": str(order_id)},
        {"order_number": str(order_id)},
        {"orderNumber": str(order_id)},
    ]
    if ObjectId.is_valid(order_id):
        candidates.append({"_id": ObjectId(order_id)})
    return {"$or": candidates}


def _normalize_order_pricing(order: dict[str, Any]) -> dict[str, Any]:
    pricing = order.get("pricing")
    if not isinstance(pricing, dict):
        pricing = {}
        order["pricing"] = pricing

    total_minor = pricing.get("totalMinor")
    if total_minor is None:
        total_minor = order.get("total_minor")
    
    subtotal_minor = pricing.get("subtotalMinor")
    if subtotal_minor is None:
        subtotal_minor = order.get("subtotal_minor")

    tax_minor = pricing.get("taxMinor", order.get("tax_minor", 0))
    shipping_minor = pricing.get("shippingMinor", order.get("shipping_minor", 0))
    discount_minor = pricing.get("discountMinor", order.get("discount_minor", 0))

    if total_minor is not None and "total" not in pricing:
        pricing["total"] = round(float(total_minor) / 100.0, 2)
    if subtotal_minor is not None and "subtotal" not in pricing:
        pricing["subtotal"] = round(float(subtotal_minor) / 100.0, 2)
    if tax_minor is not None and "tax" not in pricing:
        pricing["tax"] = round(float(tax_minor) / 100.0, 2)
    if shipping_minor is not None and "shipping" not in pricing:
        pricing["shipping"] = round(float(shipping_minor) / 100.0, 2)
    if discount_minor is not None and "discount" not in pricing:
        pricing["discount"] = round(float(discount_minor) / 100.0, 2)

    if "total" in pricing and order.get("total") is None:
        order["total"] = pricing["total"]
    if "total" in pricing and order.get("totalAmount") is None:
        order["totalAmount"] = pricing["total"]
    if "subtotal" in pricing and order.get("subtotal") is None:
        order["subtotal"] = pricing["subtotal"]

    return order


def _normalize_order_response(order: dict[str, Any]) -> dict[str, Any]:
    _normalize_order_pricing(order)
    order_id_str = str(order.get("id") or order.get("_id") or "")
    order_num = order.get("orderNumber") or order.get("order_number") or (f"ORD-{order_id_str[-8:].upper()}" if order_id_str else "ORD-00000000")
    order["orderNumber"] = order_num
    order["order_number"] = order_num
    return order


def order_list_filter(*, search=None, status=None, payment_status=None, fulfillment_status=None, user_id=None, user_email=None):
    and_conditions: list[dict[str, Any]] = []

    if user_id or user_email:
        user_clauses: list[dict[str, Any]] = []
        if user_id:
            user_clauses.extend([
                {"user_id": user_id},
                {"customer_id": user_id},
                {"userId": user_id},
                {"customerId": user_id},
                {"customer.id": user_id},
            ])
            from bson import ObjectId
            if ObjectId.is_valid(user_id):
                oid = ObjectId(user_id)
                user_clauses.extend([
                    {"user_id": oid},
                    {"customer_id": oid},
                    {"userId": oid},
                    {"customerId": oid},
                    {"customer.id": oid},
                ])
        if user_email and user_email.strip():
            pat = f"^{re.escape(user_email.strip())}$"
            user_clauses.append({"$and": [{"source": {"$ne": "operator"}}, {"$or": [
                {"email": {"$regex": pat, "$options": "i"}},
                {"shippingAddress.email": {"$regex": pat, "$options": "i"}},
                {"billingAddress.email": {"$regex": pat, "$options": "i"}},
                {"customer.email": {"$regex": pat, "$options": "i"}},
            ]}]})
        if user_clauses:
            and_conditions.append({"$or": user_clauses})

    if status:
        and_conditions.append({"status": status})

    if payment_status:
        and_conditions.append({
            "$or": [
                {"paymentStatus": payment_status},
                {"payment_status": payment_status},
                {"payment.paymentStatus": payment_status},
            ]
        })

    if fulfillment_status:
        and_conditions.append({
            "$or": [
                {"fulfillmentStatus": fulfillment_status},
                {"fulfillment_status": fulfillment_status},
            ]
        })

    if search and search.strip():
        pattern = re.escape(search.strip())
        and_conditions.append({
            "$or": [
                {"orderNumber": {"$regex": pattern, "$options": "i"}},
                {"order_number": {"$regex": pattern, "$options": "i"}},
                {"email": {"$regex": pattern, "$options": "i"}},
                {"customer_id": {"$regex": pattern, "$options": "i"}},
                {"user_id": {"$regex": pattern, "$options": "i"}},
                *[{field: {"$regex": pattern, "$options": "i"}} for field in (
                    "customer_name", "customerName", "customer.name", "firstName", "lastName",
                    "phone", "shippingAddress.phone", "shippingAddress.firstName", "shippingAddress.lastName",
                    "items.name", "items.sku",
                )],
            ]
        })

    if len(and_conditions) == 1:
        filters = and_conditions[0]
    elif len(and_conditions) > 1:
        filters = {"$and": and_conditions}
    else:
        filters = {}

    return filters


async def list_orders(
    db: Session, *, tenant_slug: str, db_name: str,
    search: str | None = None, status: str | None = None,
    payment_status: str | None = None, fulfillment_status: str | None = None,
    page: int = 1, per_page: int = 50,
    user_id: str | None = None,
    user_email: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    filters = order_list_filter(search=search, status=status, payment_status=payment_status,
        fulfillment_status=fulfillment_status, user_id=user_id, user_email=user_email)

    cursor = (
        mongo_db["commerce_orders"]
        .find(filters)
        .sort([("createdAt", -1), ("_id", -1)])
        .skip((page - 1) * per_page)
        .limit(per_page)
    )
    total, items = await asyncio.gather(
        mongo_db["commerce_orders"].count_documents(filters),
        cursor.to_list(length=per_page),
    )
    public_items = []
    for item in items:
        public = _json_safe(item)
        public["id"] = str(public.pop("_id"))
        _normalize_order_response(public)
        public_items.append(public)
    return public_items, total


async def get_order_by_id(db_name: str, order_id: str) -> dict[str, Any] | None:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    doc = await mongo_db["commerce_orders"].find_one(_order_filter(order_id))
    if doc:
        public = _json_safe(doc)
        public["id"] = str(public.pop("_id"))
        _normalize_order_response(public)
        return public
    return None


async def _order_or_raise(db_name: str, order_id: str) -> dict[str, Any]:
    order = await get_order_by_id(db_name, order_id)
    if not order:
        raise NotFoundError(f"Order '{order_id}' not found")
    return order


async def create_order(
    db: Session, *, tenant_slug: str, tenant_id: str, db_name: str,
    actor_user_id: str, payload: dict[str, Any], provider: str | None = None
) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    from bson import ObjectId
    from fastapi import HTTPException
    from app.services.commerce_cart import _governed_catalog_price, _minor_amount

    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)

    from app.services.commerce_offline import resolve_fulfillment, order_options, validate_payment
    fulfillment = await resolve_fulfillment(mongo_db, payload)
    pickup = fulfillment['fulfillmentMethod'] == 'pickup'
    options = await order_options(mongo_db)
    method = str((payload.get('payment') or {}).get('method') or provider or options['defaultPaymentMethods'][fulfillment['fulfillmentMethod']] or '')
    cash = await validate_payment(db_name, method, tenant_id)
    if not pickup and not payload.get('shippingAddress'):
        raise HTTPException(422, 'A delivery address is required for delivery.')

    now = datetime.now()
    raw_items = payload.get("items") or []
    if not raw_items:
        raise HTTPException(status_code=400, detail="Order must contain at least one item.")

    # Bulk-preload referenced products and variants in parallel to eliminate N+1 find_one calls.
    product_oids: list[ObjectId] = []
    product_str_ids: list[str] = []
    product_slugs: list[str] = []
    variant_oids: list[ObjectId] = []
    variant_str_ids: list[str] = []
    for raw_item in raw_items:
        pid = str(raw_item.get("productId") or raw_item.get("id") or raw_item.get("_id") or "")
        if pid:
            if ObjectId.is_valid(pid):
                product_oids.append(ObjectId(pid))
            else:
                product_str_ids.append(pid)
        slug = raw_item.get("slug")
        if slug:
            product_slugs.append(str(slug))
        vid = str(raw_item.get("variantId") or (raw_item.get("selectedVariant") or {}).get("id") or "")
        if vid:
            if ObjectId.is_valid(vid):
                variant_oids.append(ObjectId(vid))
            else:
                variant_str_ids.append(vid)

    product_or: list[dict[str, Any]] = []
    if product_oids:
        product_or.append({"_id": {"$in": list(dict.fromkeys(product_oids))}})
    if product_str_ids:
        product_or.append({"_id": {"$in": list(dict.fromkeys(product_str_ids))}})
    if product_slugs:
        product_or.append({"slug": {"$in": list(dict.fromkeys(product_slugs))}})

    variant_or: list[dict[str, Any]] = []
    if variant_oids:
        variant_or.append({"_id": {"$in": list(dict.fromkeys(variant_oids))}})
    if variant_str_ids:
        variant_or.append({"_id": {"$in": list(dict.fromkeys(variant_str_ids))}})

    async def _empty_list() -> list[dict[str, Any]]:
        return []

    loaded_products, loaded_variants = await asyncio.gather(
        mongo_db["commerce_products"].find({"$or": product_or}).to_list(length=max(1, len(raw_items) * 2))
        if product_or
        else _empty_list(),
        mongo_db["commerce_variants"].find({"$or": variant_or}).to_list(length=max(1, len(raw_items) * 2))
        if variant_or
        else _empty_list(),
    )
    products_by_id = {str(p["_id"]): p for p in loaded_products}
    products_by_slug = {str(p["slug"]): p for p in loaded_products if p.get("slug")}
    variants_by_id = {str(v["_id"]): v for v in loaded_variants}

    items: list[dict[str, Any]] = []
    subtotal_minor = 0

    for raw_item in raw_items:
        item = dict(raw_item)
        product_id = str(item.get("productId") or item.get("id") or item.get("_id") or "")
        variant_id = str(item.get("variantId") or (item.get("selectedVariant") or {}).get("id") or "")

        product = products_by_id.get(product_id) if product_id else None
        if not product and item.get("slug"):
            product = products_by_slug.get(str(item.get("slug")))

        variant = variants_by_id.get(variant_id) if variant_id else None

        # Recalculate authoritative catalog price ignoring any client-submitted prices
        if product:
            governed = await _governed_catalog_price(
                mongo_db, product_id=str(product["_id"]), variant_id=variant_id
            )
            if governed and "unitPriceMinor" in governed:
                unit_price_minor = int(governed["unitPriceMinor"])
            else:
                cat_price = (variant or {}).get("price")
                if cat_price is None:
                    p_pricing = product.get("pricing") if isinstance(product.get("pricing"), dict) else {}
                    cat_price = p_pricing.get("price") or p_pricing.get("basePrice") or product.get("price")
                unit_price_minor = _minor_amount(cat_price)
        elif variant and variant.get("price") is not None:
            unit_price_minor = _minor_amount(variant.get("price"))
        else:
            unit_price_minor = _minor_amount(item.get("price") or item.get("unitPriceMinor"))

        quantity = max(1, int(item.get("quantity") or 1))
        line_total_minor = unit_price_minor * quantity
        subtotal_minor += line_total_minor

        external_line_id = item.get("externalLineId") or item.get("orderLineId") or item.get("cartItemId")
        if external_line_id is not None:
            item["externalLineId"] = str(external_line_id)
        order_line_id = str(ObjectId())
        item["orderLineId"] = order_line_id
        item["productId"] = str(product["_id"]) if product else (product_id or None)
        item["variantId"] = str(variant["_id"]) if variant else (variant_id or None)
        item["name"] = (product.get("name") if product else item.get("name")) or ""
        item["sku"] = (variant or {}).get("sku") or (product.get("sku") if product else item.get("sku"))
        item["unitPriceMinor"] = unit_price_minor
        item["lineTotalMinor"] = line_total_minor
        item["unit_price_minor"] = unit_price_minor
        item["line_total_minor"] = line_total_minor
        item["price"] = unit_price_minor / 100.0
        item["total"] = line_total_minor / 100.0
        item["quantity"] = quantity
        items.append(item)

    shipping_minor = int(round(float((payload.get("pricing") or {}).get("shipping") or 0) * 100))
    tax_minor = int(round(float((payload.get("pricing") or {}).get("tax") or 0) * 100))
    currency = payload.get("currency") or (items[0].get("currency") if items else "INR")
    coupon_code = str(payload.get('couponCode') or (payload.get('coupon') or {}).get('code') or '').strip().upper()
    coupon_snapshot = None
    if coupon_code:
        from app.services.commerce_checkout import _coupon_discount
        discount_minor, _, _ = await _coupon_discount(db_name, coupon_code, items, subtotal_minor,
            identity=str(actor_user_id or payload.get('email') or ''), user_id=actor_user_id, currency=currency)
        from app.services import business_discounts
        coupon_snapshot = await business_discounts.coupon(db_name, coupon_code, 'commerce', subtotal_minor, currency)
        if not coupon_snapshot:
            raise HTTPException(422, 'Apply this legacy coupon through checkout, where its usage limits are enforced.')
    else:
        discount_minor = int(round(float((payload.get("pricing") or {}).get("discount") or 0) * 100))
        if discount_minor:
            from app.services.business_discounts import require as require_discount
            require_discount(db_name, 'manual', legacy=True)
            if discount_minor < 0 or discount_minor > subtotal_minor:
                raise HTTPException(422, 'Discount must be between zero and the order subtotal.')
    total_minor = max(0, subtotal_minor + shipping_minor + tax_minor - discount_minor)

    if pickup:
        from app.services.commerce_checkout import _tax_amount
        shipping_minor = 0
        tax_minor, inclusive = await _tax_amount(db_name, subtotal_minor - discount_minor, fulfillment['pickupLocation'])
        total_minor = max(0, subtotal_minor - discount_minor + (0 if inclusive else tax_minor))

    order_data = {
        "user_id": actor_user_id,
        "customer_id": actor_user_id,
        "tenant_id": tenant_id,
        "idempotencyKey": payload.get("idempotencyKey") or uuid4().hex,
        "items": items,
        "fulfillmentAllocatedQuantities": {
            str(item["orderLineId"]): 0 for item in items
        },
        "pricing": {
            "subtotal": subtotal_minor / 100.0,
            "shipping": shipping_minor / 100.0,
            "discount": discount_minor / 100.0,
            "tax": tax_minor / 100.0,
            "total": total_minor / 100.0,
        },
        "subtotal_minor": subtotal_minor,
        "shipping_minor": shipping_minor,
        "tax_minor": tax_minor,
        "discount_minor": discount_minor,
        "total_minor": total_minor,
        "paid_minor": 0,
        "balance_minor": total_minor,
        **fulfillment,
        "shippingMethod": 'pickup' if pickup else (payload.get('shipping') or {}).get('method'),
        "shippingAddress": None if pickup else payload.get("shippingAddress"),
        "billingAddress": payload.get("billingAddress"),
        "paymentMethod": method,
        "payment": {'method': method, 'paymentStatus': 'pending'},
        "shipping": payload.get("shipping"),
        "email": payload.get("email"),
        "currency": currency,
        "fulfillmentStatus": payload.get("fulfillmentStatus", "unfulfilled"),
        "notes": payload.get("notes"),
        "coupon": coupon_snapshot,
        "orderNumber": payload.get("orderNumber") or payload.get("order_number") or f"ORD-{uuid4().hex[:8].upper()}",
        "order_number": payload.get("orderNumber") or payload.get("order_number") or f"ORD-{uuid4().hex[:8].upper()}",
        "statusHistory": payload.get("statusHistory", []),
        "status": "confirmed" if cash else "pending_payment",
        "paymentStatus": "pending",
        "createdAt": now,
        "updatedAt": now,
    }
    result = await mongo_db["commerce_orders"].insert_one(order_data)
    order_data["id"] = str(result.inserted_id)
    order_data["_id"] = str(result.inserted_id)
    _normalize_order_response(order_data)
    return _json_safe(order_data)


async def update_order_status(db_name: str, order_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    from app.services.commerce_order_state import (
        transition_order_status,
        set_payment_status,
        recompute_fulfillment_status,
        get_order_by_id,
    )

    reason = payload.get("reason")
    actor = payload.get("actor") or {"type": "operator", "id": "admin"}

    if "status" in payload and payload["status"]:
        await transition_order_status(
            db_name=db_name,
            order_id=order_id,
            to_status=payload["status"],
            actor=actor,
            reason=reason,
        )

    if "paymentStatus" in payload and payload["paymentStatus"]:
        await set_payment_status(
            db_name=db_name,
            order_id=order_id,
            to_status=payload["paymentStatus"],
            actor=actor,
            reason=reason,
        )

    if "fulfillmentStatus" in payload:
        await recompute_fulfillment_status(
            db_name=db_name,
            order_id=order_id,
            actor=actor,
        )

    updated_order = await get_order_by_id(db_name, order_id)
    order_data = _json_safe(updated_order)
    order_data["id"] = str(order_data.get("_id"))
    return {"success": True, "status": order_data.get("status"), "data": order_data}


async def get_order_finance_detail(
    db: Session, *, tenant_slug: str, db_name: str, order_id: str
) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)

    order = await mongo_db["commerce_orders"].find_one(_order_filter(order_id))
    if not order:
        raise NotFoundError(f"Order '{order_id}' not found")

    payments_cursor = mongo_db["commerce_payments"].find({"order_id": order_id})
    payments = await payments_cursor.to_list(length=100)

    refunds_cursor = mongo_db["commerce_refunds"].find({"order_id": order_id})
    refunds = await refunds_cursor.to_list(length=100)

    return _json_safe({
        "order_id": order_id,
        "total_minor": order.get("total_minor", 0),
        "paid_minor": order.get("paid_minor", 0),
        "refunded_minor": order.get("refunded_minor", 0),
        "balance_minor": order.get("balance_minor", 0),
        "payments": [{**p, "id": str(p["_id"])} for p in payments],
        "refunds": [{**r, "id": str(r["_id"])} for r in refunds],
    })


async def issue_order_invoice(
    db: Session, *, tenant_slug: str, db_name: str, actor_user_id: str, order_id: str
) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)

    order = await mongo_db["commerce_orders"].find_one(_order_filter(order_id))
    if not order:
        raise NotFoundError(f"Order '{order_id}' not found")

    order_id_str = str(order["_id"])
    order_num = order.get("orderNumber") or order.get("order_number") or f"ORD-{order_id_str[-8:].upper()}"
    existing = await mongo_db["commerce_invoices"].find_one({
        "$or": [
            {"order_id": order_id_str},
            {"order_id": order_num},
            {"order_id": order_id},
            {"order_number": order_num},
        ]
    })
    if existing and existing.get("items") and existing.get("billing_address"):
        existing_public = _json_safe(existing)
        existing_public["id"] = str(existing_public.pop("_id"))
        return existing_public

    invoice_number = (existing and existing.get("invoice_number")) or f"INV-{order_num.replace('ORD-', '')}"
    now = datetime.now()

    pricing = order.get("pricing") or {}
    total_minor = int(order.get("total_minor") or (float(pricing.get("total") or 0) * 100))
    subtotal_minor = int(order.get("subtotal_minor") or (float(pricing.get("subtotal") or 0) * 100))
    discount_minor = int(order.get("discount_minor") or (float(pricing.get("discount") or 0) * 100))
    tax_minor = int(order.get("tax_minor") or (float(pricing.get("tax") or 0) * 100))
    shipping_minor = int(order.get("shipping_minor") or (float(pricing.get("shipping") or 0) * 100))
    total_amount = total_minor / 100 if total_minor else float(pricing.get("total") or 0)

    shipping_addr = order.get("shippingAddress") or order.get("shipping_address") or {}
    billing_addr = order.get("billingAddress") or order.get("billing_address") or shipping_addr or {}
    first_name = shipping_addr.get("firstName") or billing_addr.get("firstName") or ""
    last_name = shipping_addr.get("lastName") or billing_addr.get("lastName") or ""
    customer_name = f"{first_name} {last_name}".strip() or order.get("customer_name") or order.get("customerName") or "Customer"
    customer_email = order.get("email") or order.get("customer_email") or shipping_addr.get("email") or billing_addr.get("email") or ""
    customer_phone = shipping_addr.get("phone") or billing_addr.get("phone") or order.get("phone") or ""

    raw_items = order.get("items") or order.get("lines") or []
    items = []
    for item in raw_items:
        qty = int(item.get("quantity") or 1)
        price = float(item.get("price") or (item.get("unitPriceMinor") or 0) / 100 or 0.0)
        items.append({
            "productId": str(item.get("productId") or item.get("id") or ""),
            "name": item.get("name") or item.get("title") or "Item",
            "sku": item.get("sku") or "",
            "quantity": qty,
            "price": price,
            "variantTitle": item.get("variantTitle") or item.get("variant_title") or None,
            "total": round(price * qty, 2),
        })

    order_id_str = str(order["_id"])
    order_num = order.get("orderNumber") or order.get("order_number") or f"ORD-{order_id_str[-8:].upper()}"

    invoice_data = {
        "order_id": order_id_str,
        "order_number": order_num,
        "customer_id": str(order.get("customer_id") or order.get("user_id") or ""),
        "customer_name": customer_name,
        "customer_email": customer_email,
        "customer_phone": customer_phone,
        "billing_address": billing_addr,
        "shipping_address": shipping_addr,
        "items": items,
        "invoice_number": invoice_number,
        "status": "issued",
        "currency": order.get("currency", "INR"),
        "subtotal_minor": subtotal_minor,
        "discount_minor": discount_minor,
        "tax_minor": tax_minor,
        "shipping_minor": shipping_minor,
        "total_minor": total_minor,
        "subtotal": subtotal_minor / 100,
        "discount": discount_minor / 100,
        "tax": tax_minor / 100,
        "shipping": shipping_minor / 100,
        "total": total_amount,
        "total_amount": total_amount,
        "payment_method": order.get("paymentMethod") or order.get("payment_method"),
        "payment_status": order.get("paymentStatus") or order.get("payment_status") or "paid",
        "issued_at": (existing and existing.get("issued_at")) or now.isoformat(),
        "issued_by_user_id": actor_user_id,
        "createdAt": (existing and existing.get("createdAt")) or now,
        "updatedAt": now,
    }
    if existing:
        await mongo_db["commerce_invoices"].update_one({"_id": existing["_id"]}, {"$set": invoice_data})
        invoice_data["id"] = str(existing["_id"])
    else:
        result = await mongo_db["commerce_invoices"].insert_one(invoice_data)
        invoice_data["id"] = str(result.inserted_id)

    await mongo_db["commerce_orders"].update_one(
        _order_filter(order_id),
        {"$set": {
            "invoice_id": invoice_data["id"],
            "invoice_number": invoice_number,
            "invoiceNumber": invoice_number,
            "invoice_issued_at": invoice_data["issued_at"],
            "invoiceIssuedAt": invoice_data["issued_at"],
            "updatedAt": now,
        }}
    )

    return _json_safe(invoice_data)


async def update_order(db_name: str, order_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    protected = {"status", "paymentStatus", "payment_status", "fulfillmentStatus", "fulfillment_status"}
    if protected.intersection(payload):
        raise ValidationError("Order lifecycle, payment and fulfillment status cannot be updated via PUT. Use the dedicated order actions.")
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    now = datetime.now()

    existing = await mongo_db["commerce_orders"].find_one(_order_filter(order_id))
    if not existing:
        raise NotFoundError(f"Order '{order_id}' not found")

    update_data: dict[str, Any] = {"updatedAt": now}
    # Tracking & Carrier
    if "trackingNumber" in payload:
        update_data["trackingNumber"] = payload["trackingNumber"]
        update_data["shipping.trackingNumber"] = payload["trackingNumber"]
    if "carrier" in payload:
        update_data["carrier"] = payload["carrier"]
        update_data["shipping.carrier"] = payload["carrier"]

    # Notes, Email, Phone, Currency
    if "notes" in payload:
        update_data["notes"] = payload["notes"]
    if "email" in payload:
        update_data["email"] = payload["email"]
    if "phone" in payload:
        update_data["phone"] = payload["phone"]
    if "currency" in payload:
        update_data["currency"] = payload["currency"]

    # Shipping Address
    if "shippingAddress" in payload and isinstance(payload["shippingAddress"], dict):
        addr = dict(payload["shippingAddress"])
        street = addr.get("address1") or addr.get("street") or addr.get("addressLine1") or ""
        zip_code = addr.get("postalCode") or addr.get("zip") or addr.get("zipCode") or ""
        country = str(addr.get("country") or addr.get("countryCode") or "").strip()
        country_code = str(addr.get("countryCode") or "").strip()
        if not country_code:
            if len(country) == 2:
                country_code = country.upper()
            elif "united states" in country.lower() or "us" in country.lower():
                country_code = "US"
            elif "india" in country.lower() or "in" in country.lower():
                country_code = "IN"
            else:
                country_code = country[:2].upper() if len(country) >= 2 else "US"

        addr["address1"] = street
        addr["street"] = street
        addr["addressLine1"] = street
        addr["postalCode"] = zip_code
        addr["zip"] = zip_code
        addr["country"] = country or country_code
        addr["countryCode"] = country_code.upper()
        if "phone" in payload and not addr.get("phone"):
            addr["phone"] = payload["phone"]
        if "email" in payload and not addr.get("email"):
            addr["email"] = payload["email"]
        update_data["shippingAddress"] = addr

    # Billing Address
    if "billingAddress" in payload and isinstance(payload["billingAddress"], dict):
        update_data["billingAddress"] = payload["billingAddress"]

    # Customer Name
    if "customer" in payload and payload["customer"]:
        cust = str(payload["customer"]).strip().split(" ", 1)
        first_name = cust[0]
        last_name = cust[1] if len(cust) > 1 else ""
        update_data["customer_name"] = payload["customer"]
        update_data["customerName"] = payload["customer"]
        if "shippingAddress" not in update_data:
            update_data["shippingAddress.firstName"] = first_name
            if last_name:
                update_data["shippingAddress.lastName"] = last_name

    doc = await mongo_db["commerce_orders"].find_one_and_update(
        _order_filter(order_id),
        {"$set": update_data},
        return_document=ReturnDocument.AFTER,
    )
    if not doc:
        raise NotFoundError(f"Order '{order_id}' not found")
    public = _json_safe(doc)
    public["id"] = str(public.pop("_id"))
    _normalize_order_response(public)
    return public


async def delete_order(db_name: str, order_id: str) -> bool:
    from app.services.errors import ValidationError
    raise ValidationError("Orders cannot be deleted. Use the cancel action instead.")
