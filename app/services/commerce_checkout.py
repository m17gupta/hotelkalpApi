from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from typing import Any
from uuid import uuid4

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.repositories.commerce.provider import get_provider_details, is_enabled_manual_payment_method
from app.services import commerce_cart, commerce_shipping
from app.services.commerce_inventory import consume_order_inventory, release_order_inventory, reserve_order_inventory
from app.services.commerce_order_state import transition_order_status
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.utils.payment.base import CreateOrderInput
from app.utils.payment.registry import get_gateway


QUOTE_TTL_MINUTES = 15


def _db(db_name: str):
    return get_runtime_motor_database(get_settings(), database_name=db_name)


def _identifier(value: str) -> Any:
    try:
        return ObjectId(value)
    except Exception:
        return value


def _json_hash(payload: Any) -> str:
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _public(document: dict[str, Any]) -> dict[str, Any]:
    result = dict(document)
    if "_id" in result:
        result["id"] = str(result.pop("_id"))
    return result


def _utc_datetime(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _missing_provider_credentials(provider: str, credentials: dict[str, Any] | None) -> list[str]:
    if not credentials:
        return ["configuration"]
    required_fields = (
        (("apiKey", "clientId"), "clientID")
        if provider.lower() == "paypal"
        else (("apiKey",), "apiKey"),
        (("apiSecret", "clientSecret"), "clientSecret")
        if provider.lower() == "paypal"
        else (("apiSecret",), "apiSecret"),
    )
    missing: list[str] = []
    for aliases, label in required_fields:
        if any(credentials.get(alias) for alias in aliases):
            continue
        missing.append(label)
    return missing


def _cart_fingerprint(items: list[dict[str, Any]]) -> str:
    return _json_hash([
        {
            "cartItemId": item.get("cartItemId"),
            "productId": item.get("productId"),
            "variantId": item.get("variantId"),
            "quantity": item.get("quantity"),
            "unitPriceMinor": item.get("unitPriceMinor"),
            "priceRevisionId": item.get("priceRevisionId"),
            "priceRevisionChecksum": item.get("priceRevisionChecksum"),
            "stockTracked": item.get("stockTracked"),
            "currency": item.get("currency"),
        }
        for item in items
    ])


async def _current_items(db_name: str, session_id: str, user_id: str | None) -> list[dict[str, Any]]:
    cart = await commerce_cart.get_or_create_cart(db_name, session_id, user_id)
    items = cart["items"]
    if not items:
        raise ValidationError("The cart is empty")
    canonical: list[dict[str, Any]] = []
    from app.services.capability_policy import inventory_tracking_enabled
    inventory_enabled = await inventory_tracking_enabled(db_name)
    for item in items:
        canonical.append(await commerce_cart.canonical_cart_item(db_name, item, inventory_enabled=inventory_enabled))
    return canonical


async def _coupon_discount(
    db_name: str, code: str | None, items: list[dict[str, Any]], subtotal: int,
    *, identity: str, user_id: str | None, currency: str,
) -> tuple[int, str | None, bool]:
    if not code:
        return 0, None, False
    from app.services import business_discounts
    business_discounts.require(db_name,legacy=True)
    shared=await business_discounts.coupon(db_name,code,'commerce',subtotal,currency)
    if shared:return shared['amountMinor'],shared['code'],False
    coupon = await _db(db_name)["commerce_coupons"].find_one({"code": code.strip().upper()})
    if not coupon or coupon.get("status", "active") != "active":
        raise ValidationError("Coupon is invalid or inactive")
    now = datetime.now(UTC)
    for field, message, future in (("starts_at", "Coupon is not active yet", True), ("expires_at", "Coupon has expired", False)):
        value = coupon.get(field)
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=UTC)
            if (future and now < value) or (not future and now > value):
                raise ValidationError(message)
    maximum_uses = coupon.get("max_total_uses")
    if maximum_uses is not None and int(coupon.get("used_count", 0)) >= int(maximum_uses):
        raise ValidationError("Coupon usage limit has been reached")
    coupon_currency = str(coupon.get("currency") or "").upper()
    kind = str(coupon.get("discount_type", "fixed")).lower()
    value = float(coupon.get("discount_value", 0))

    rate = 1.0
    if coupon_currency and coupon_currency != currency.upper():
        if kind in {"percentage", "percent", "free_shipping"}:
            pass
        else:
            bp = await _db(db_name)["business_blueprints_v2"].find_one({})
            rates = (bp or {}).get("localization", {}).get("exchangeRates", {})
            c_rate = float(rates.get(coupon_currency, 1.0))
            target_rate = float(rates.get(currency.upper(), 1.0))
            if c_rate > 0 and target_rate > 0:
                rate = target_rate / c_rate
            else:
                raise ValidationError("Coupon currency does not match the cart")

    min_subtotal = int(round(int(coupon.get("minimum_subtotal_minor", 0)) * rate))
    if subtotal < min_subtotal:
        raise ValidationError("Cart does not meet the coupon minimum")
    allowed_users = {str(value).lower() for value in coupon.get("user_ids") or []}
    if allowed_users and str(user_id or identity).lower() not in allowed_users:
        raise ValidationError("Coupon is not assigned to this customer")
    if coupon.get("new_users_only") or coupon.get("first_order_only"):
        previous = await _db(db_name)["commerce_orders"].find_one({
            "$or": [{"user_id": user_id}, {"email": identity}] if user_id else [{"email": identity}],
            "status": {"$ne": "cancelled"},
        })
        if previous:
            raise ValidationError("Coupon is limited to a customer's first order")
    applicable_variants = set(coupon.get("applicable_variant_ids") or [])
    applicable_categories = set(coupon.get("applicable_category_ids") or [])
    applicable_products = set(coupon.get("applicable_product_ids") or [])
    excluded_products = set(coupon.get("excluded_product_ids") or [])
    eligible_items = [item for item in items if item.get("productId") not in excluded_products]
    eligible = sum(int(item["unitPriceMinor"]) * int(item["quantity"]) for item in eligible_items) if not applicable_variants and not applicable_categories and not applicable_products else sum(
        int(item["unitPriceMinor"]) * int(item["quantity"])
        for item in eligible_items
        if item.get("variantId") in applicable_variants
        or item.get("productId") in applicable_products
        or bool(set(item.get("categoryIds") or []) & applicable_categories)
    )
    if kind in {"percentage", "percent"}:
        discount = int(round(eligible * value / 100.0))
    elif kind == "free_shipping":
        discount = 0
    else:
        if coupon.get("discount_value_minor") is not None:
            discount = int(round(int(coupon["discount_value_minor"]) * rate))
        elif value > 0:
            discount = int(round(value * 100 * rate))
        else:
            discount = 0

    maximum = coupon.get("maximum_discount_minor")
    if maximum is not None:
        discount = min(discount, int(round(int(maximum) * rate)))
    return min(max(0, discount), subtotal), str(coupon.get("code", code)).upper(), kind == "free_shipping"


async def _redeem_coupon(
    *,
    db_name: str,
    code: str | None,
    order_id: str,
    identity: str,
    discount_minor: int = 0,
    free_shipping: bool = False,
    shared_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not code:
        return None
    from app.services import business_discounts
    business_discounts.require(db_name, legacy=True)
    database = _db(db_name)
    coupon = await database["commerce_coupons"].find_one({"code": code})
    if shared_snapshot:
        current = await business_discounts.coupon(db_name, code, 'commerce', shared_snapshot['baseMinor'], shared_snapshot['currency'])
        if current != shared_snapshot or current['amountMinor'] != discount_minor:
            raise ConflictError('Coupon changed. Request a fresh checkout quote.')
        return {'id': current['id'], 'code': current['code'], 'description': current['reason'],
                'discount_type': 'fixed', 'discount_value': current['amount'], 'discount_minor': discount_minor,
                'discount_amount': current['amount'], 'free_shipping': False, 'source': 'business_discount',
                'revision': current['revision']}
    if not coupon:
        raise ConflictError('Coupon disappeared before order creation. Request a fresh quote.')
    coupon_id = str(coupon["_id"])
    usage = database["commerce_coupon_usage"]
    usage_key = f"{coupon_id}:{identity}"
    max_per_user = int(coupon.get("max_uses_per_user", 1))
    existing = await usage.find_one({"_id": usage_key})
    if existing:
        result = await usage.update_one({"_id": usage_key, "usedCount": {"$lt": max_per_user}}, {"$inc": {"usedCount": 1}, "$set": {"updatedAt": datetime.now(UTC)}})
        if result.matched_count != 1:
            raise ConflictError("Coupon per-customer usage limit has been reached")
    else:
        try:
            await usage.insert_one({"_id": usage_key, "couponId": coupon_id, "identity": identity, "usedCount": 1, "createdAt": datetime.now(UTC)})
        except DuplicateKeyError as exc:
            raise ConflictError("Coupon is already being redeemed; retry checkout") from exc
    coupon_filter: dict[str, Any] = {"_id": coupon["_id"], "status": "active"}
    if coupon.get("max_total_uses") is not None:
        coupon_filter["used_count"] = {"$lt": int(coupon["max_total_uses"])}
    redeemed = await database["commerce_coupons"].update_one(coupon_filter, {"$inc": {"used_count": 1}, "$set": {"updatedAt": datetime.now(UTC)}})
    if redeemed.matched_count != 1:
        await usage.update_one({"_id": usage_key}, {"$inc": {"usedCount": -1}})
        raise ConflictError("Coupon usage limit was reached during checkout")
    await database["commerce_coupon_redemptions"].create_index([("couponId", 1), ("orderId", 1)], unique=True, name="coupon_order_redemption_unique")
    await database["commerce_coupon_redemptions"].insert_one({
        "couponId": coupon_id,
        "code": code,
        "orderId": order_id,
        "identity": identity,
        "discountMinor": discount_minor,
        "discountAmount": round(discount_minor / 100, 2),
        "freeShipping": free_shipping,
        "createdAt": datetime.now(UTC),
    })
    return {
        "id": coupon_id,
        "code": code,
        "description": coupon.get("description", ""),
        "discount_type": coupon.get("discount_type", "fixed"),
        "discount_value": coupon.get("discount_value", 0),
        "discount_minor": discount_minor,
        "discount_amount": round(discount_minor / 100, 2),
        "free_shipping": free_shipping or coupon.get("discount_type") == "free_shipping",
    }


async def _release_coupon_redemption(*, db_name: str, order_id: str) -> None:
    database = _db(db_name)
    redemption = await database["commerce_coupon_redemptions"].find_one_and_delete({"orderId": order_id})
    if not redemption:
        return
    await database["commerce_coupons"].update_one({"_id": _identifier(str(redemption["couponId"])), "used_count": {"$gt": 0}}, {"$inc": {"used_count": -1}})
    usage_key = f"{redemption['couponId']}:{redemption['identity']}"
    await database["commerce_coupon_usage"].update_one({"_id": usage_key, "usedCount": {"$gt": 0}}, {"$inc": {"usedCount": -1}})


async def release_coupon_redemption(*, db_name: str, order_id: str) -> None:
    await _release_coupon_redemption(db_name=db_name, order_id=order_id)


async def _tax_amount(db_name: str, taxable: int, address: dict[str, Any], *, session=None) -> tuple[int, bool]:
    cursor = _db(db_name)["commerce_tax_profiles"].find({"status": "active"}, session=session).limit(1)
    profiles = await cursor.to_list(length=1)
    if not profiles:
        return 0, False
    country = str(address.get("countryCode", "")).upper()
    state = str(address.get("state") or "").lower()
    for rule in profiles[0].get("rules") or []:
        if not rule.get("enabled", True):
            continue
        rule_country = str(rule.get("countryCode") or rule.get("country") or "").upper()
        rule_state = str(rule.get("state") or "").lower()
        if rule_country and rule_country != country:
            continue
        if rule_state and rule_state != state:
            continue
        bps = int(rule.get("rateBps") or round(float(rule.get("rate", 0)) * 100))
        inclusive = bool(profiles[0].get("prices_include_tax", False) or rule.get("inclusive", False))
        tax = taxable * bps // (10_000 + bps) if inclusive and bps else taxable * bps // 10_000
        return max(0, tax), inclusive
    return 0, False


async def _commerce_config(db_name: str, *, session=None) -> dict[str, Any]:
    from copy import deepcopy
    canonical = await _db(db_name)['business_blueprints_v2'].find_one({'document_key': 'blueprint'}, session=session) or await _db(db_name)['business_blueprints_v2'].find_one({}, session=session) or {}
    config = (((canonical.get('payload') or canonical).get('verticals') or {}).get('commerce') or {}).get('configuration') or {}
    return deepcopy(config) if isinstance(config, dict) else {}


async def guest_checkout_enabled(db_name: str) -> bool:
    config = await _commerce_config(db_name)
    checkout = config.get("checkout") or {}
    return isinstance(checkout, dict) and checkout.get("guestCheckout") is True


async def _shipping_amount(db_name: str, subtotal_after_discount: int, address: dict[str, Any], currency: str = '', *, session=None) -> tuple[int, str]:
    commerce = await _commerce_config(db_name, session=session)
    from app.services.commerce_store_settings import enforce_destinations, zone_amount
    enforce_destinations(commerce, address)
    shipping = commerce.get("shipping") if isinstance(commerce.get("shipping"), dict) else {}
    matched = zone_amount(shipping, address, currency)
    if matched is not None: return matched
    threshold = shipping.get("freeShippingThresholdMinor")
    legacy = commerce.get("shippingRegions") if isinstance(commerce.get("shippingRegions"), dict) else {}
    if threshold is None:
        threshold = int((legacy.get("freeShipping") or {}).get("threshold", 0) or 0) * 100
    if threshold and subtotal_after_discount >= int(threshold):
        return 0, "free"
    country = str(address.get("countryCode", "")).upper()
    for zone in legacy.get("zones") or []:
        if zone.get("enabled", True) and country in [str(value).upper() for value in zone.get("regions") or []]:
            return max(0, int(round(float(zone.get("flatRate", 0)) * 100))), str(zone.get("id") or "standard")
    return 0, "standard"


async def create_quote(*, db_name: str, tenant_id: str, session_id: str, user_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
    items = await _current_items(db_name, session_id, user_id)
    currencies = {str(item.get("currency") or "USD").upper() for item in items}
    if len(currencies) != 1:
        raise ValidationError("A checkout cart must use one currency")
    base_currency = next(iter(currencies))

    target_currency = (payload.get("currency") or "").strip().upper()
    if target_currency and target_currency != base_currency:
        bp = await _db(db_name)["business_blueprints_v2"].find_one({})
        loc = (bp or {}).get("localization") or {}
        rates = {
            "USD": 1.0,
            "INR": 84.0,
            "EUR": 0.92,
            "GBP": 0.79,
            "CAD": 1.36,
            "AUD": 1.52,
            "JPY": 152.0,
            "AED": 3.67,
            **(loc.get("exchangeRates") or {}),
        }
        base_rate = float(rates.get(base_currency, 1.0))
        target_rate = float(rates.get(target_currency, 1.0))
        rate = (target_rate / base_rate) if base_rate > 0 else 1.0

        converted_items = []
        for item in items:
            item_copy = dict(item)
            item_copy["unitPriceMinor"] = int(round(int(item.get("unitPriceMinor", 0)) * rate))
            item_copy["price"] = round(item_copy["unitPriceMinor"] / 100, 2)
            item_copy["currency"] = target_currency
            converted_items.append(item_copy)
        items = converted_items
        currency = target_currency
    else:
        currency = base_currency

    bp = await _db(db_name)["business_blueprints_v2"].find_one({})

    from app.services.features.resolver import is_feature_enabled
    from app.services.features.registry import (
        FEATURE_SHIPPING,
        FEATURE_COUPONS_PROMOS,
        FEATURE_GST_INVOICING,
        FEATURE_INVENTORY_STOCK,
        FEATURE_ONLINE_PAYMENTS,
        FEATURE_COD_PAYMENT,
    )

    from app.services import business_discounts
    coupons_active = is_feature_enabled(FEATURE_COUPONS_PROMOS, bp, tenant_id=tenant_id)
    if payload.get('couponCode'):
        coupons_active = coupons_active or business_discounts.enabled(db_name)
        if not coupons_active: raise ValidationError('Coupons are disabled for this business')
    shipping_active = is_feature_enabled(FEATURE_SHIPPING, bp, tenant_id=tenant_id)
    tax_active = is_feature_enabled(FEATURE_GST_INVOICING, bp, tenant_id=tenant_id)

    subtotal = sum(int(item["unitPriceMinor"]) * int(item["quantity"]) for item in items)
    if coupons_active and payload.get("couponCode"):
        discount, coupon_code, coupon_free_shipping = await _coupon_discount(
            db_name, payload.get("couponCode"), items, subtotal,
            identity=str(user_id or payload.get("email") or session_id).lower(),
            user_id=user_id, currency=currency,
        )
    else:
        discount, coupon_code, coupon_free_shipping = 0, None, False

    from app.services.commerce_offline import resolve_fulfillment
    fulfillment = await resolve_fulfillment(_db(db_name), payload)
    pickup = fulfillment['fulfillmentMethod'] == 'pickup'
    if not pickup and not payload.get('shippingAddress'):
        raise ValidationError('A delivery address is required for delivery.')
    tax_address = fulfillment['pickupLocation'] if pickup else payload['shippingAddress']
    if pickup:
        shipping, shipping_method = 0, 'pickup'
    elif shipping_active:
        shipping, shipping_method = await _shipping_amount(db_name, subtotal - discount, payload.get("shippingAddress") or {}, currency)
        if payload.get("shippingRateId"):
            selected_rate = await commerce_shipping.resolve_rate(
                db_name=db_name, rate_id=payload["shippingRateId"], session_id=session_id,
                user_id=user_id, items=items, destination=payload.get("shippingAddress") or {},
                currency=currency,
            )
            shipping = int(selected_rate["amountMinor"])
            shipping_method = f"{selected_rate['provider']}:{selected_rate['serviceCode']}"
        if coupon_free_shipping:
            shipping, shipping_method = 0, "coupon-free-shipping"
    else:
        shipping, shipping_method = 0, "none"

    if tax_active:
        tax, tax_inclusive = await _tax_amount(db_name, subtotal - discount + shipping, tax_address)
    else:
        tax, tax_inclusive = 0, True

    total_minor = subtotal - discount + shipping + (0 if tax_inclusive else tax)
    pricing = {
        "subtotalMinor": subtotal,
        "discountMinor": discount,
        "shippingMinor": shipping,
        "taxMinor": tax,
        "totalMinor": total_minor,
        "subtotal": round(subtotal / 100.0, 2),
        "discount": round(discount / 100.0, 2),
        "shipping": round(shipping / 100.0, 2),
        "tax": round(tax / 100.0, 2),
        "total": round(total_minor / 100.0, 2),
        "taxInclusive": tax_inclusive,
        "currency": currency,
    }
    quote_id = str(uuid4())
    now = datetime.now(UTC)
    checksum = _json_hash({"quoteId": quote_id, "items": items, "pricing": pricing, "address": payload.get("shippingAddress"), **fulfillment})
    document = {
        "_id": quote_id,
        "tenantId": tenant_id,
        "sessionId": session_id,
        "userId": user_id,
        "items": items,
        "pricing": pricing,
        "email": payload["email"],
        **fulfillment,
        "shippingAddress": None if pickup else payload["shippingAddress"],
        "billingAddress": payload.get("billingAddress") or (None if pickup else payload["shippingAddress"]),
        "shippingMethod": 'pickup' if pickup else shipping_method if payload.get("shippingRateId") else payload.get("shippingMethod") or shipping_method,
        "shippingRateId": payload.get("shippingRateId"),
        "couponCode": coupon_code,
        "coupon_code": coupon_code,
        "couponFreeShipping": coupon_free_shipping,
        "businessCoupon": await business_discounts.coupon(db_name, coupon_code, "commerce", subtotal, currency) if coupon_code else None,
        "note": payload.get("note"),
        "cartFingerprint": _cart_fingerprint(items),
        "checksum": checksum,
        "status": "active",
        "createdAt": now,
        "expiresAt": now + timedelta(minutes=QUOTE_TTL_MINUTES),
    }
    await _db(db_name)["commerce_checkout_quotes"].insert_one(document)
    return _public(document)


async def _idempotent_result(db_name: str, scope: str, key: str, request_hash: str) -> dict[str, Any] | None:
    record = await _db(db_name)["commerce_checkout_idempotency"].find_one({"scope": scope, "key": key})
    if not record:
        return None
    if record.get("requestHash") != request_hash:
        if scope == "order":
            order_resp = record.get("response") or {}
            if order_resp.get("status") in {"pending_payment", "payment_failed"} and order_resp.get("paymentStatus") in {"pending", "failed"}:
                logger.info("Idempotency key %s reused with new payment method on uncompleted order %s", key, order_resp.get("id"))
                return None
        raise ConflictError("Idempotency-Key was already used with a different request")
    return record.get("response")


async def _claim_idempotency(db_name: str, scope: str, key: str, request_hash: str) -> dict[str, Any] | None:
    collection = _db(db_name)["commerce_checkout_idempotency"]
    await collection.create_index([("scope", 1), ("key", 1)], unique=True, name="checkout_idempotency_unique")
    try:
        await collection.insert_one({"scope": scope, "key": key, "requestHash": request_hash, "status": "processing", "createdAt": datetime.now(UTC)})
        return None
    except DuplicateKeyError:
        existing = await _idempotent_result(db_name, scope, key, request_hash)
        if existing:
            return existing
        record = await collection.find_one({"scope": scope, "key": key})
        if record and scope == "order":
            order_resp = record.get("response") or {}
            if order_resp.get("status") in {"pending_payment", "payment_failed"} and order_resp.get("paymentStatus") in {"pending", "failed"}:
                await collection.update_one(
                    {"scope": scope, "key": key},
                    {"$set": {"requestHash": request_hash, "status": "processing", "updatedAt": datetime.now(UTC)}}
                )
                return None
        raise ConflictError("An operation with this Idempotency-Key is still processing")


async def _finish_idempotency(db_name: str, scope: str, key: str, response: dict[str, Any]) -> None:
    await _db(db_name)["commerce_checkout_idempotency"].update_one(
        {"scope": scope, "key": key},
        {"$set": {"status": "completed", "response": response, "completedAt": datetime.now(UTC)}},
    )


async def get_quote_for_customer_link(*, db_name: str, tenant_id: str, quote_id: str) -> dict[str, Any]:
    quote = await _db(db_name)["commerce_checkout_quotes"].find_one(
        {"_id": quote_id, "tenantId": tenant_id}
    )
    if not quote:
        raise NotFoundError("Checkout quote was not found")
    return quote


async def _check_payment_method(db_name: str, payment_method: str) -> None:
    # Enforce availability before reserving stock or converting a previous
    # pending order to COD. A client-provided payment method is not authority.
    if not await is_enabled_manual_payment_method(db_name, payment_method):
        credentials = await get_provider_details(db_name, payment_method)
        if not credentials or not credentials.get("enabled"):
            raise ValidationError("The selected payment method is not enabled for this store.")
        if _missing_provider_credentials(payment_method, credentials):
            raise ValidationError("The selected payment provider is missing required credentials.")
        try:
            get_gateway(payment_method, credentials)
        except ValueError as exc:
            raise ValidationError("The selected payment provider is not supported.") from exc


async def create_order(*, db_name: str, tenant_id: str, session_id: str, user_id: str | None, idempotency_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not user_id:
        raise ValidationError("Authentication required. An authenticated customer account is required to place an order.")
    request_hash = _json_hash(payload)
    existing = await _idempotent_result(db_name, "order", idempotency_key, request_hash)
    if existing:
        if str(existing.get('user_id')) != str(user_id):
            raise NotFoundError('Order was not found for this customer')
        return existing
    payment_method = str(payload.get('paymentMethod') or '').strip().lower()
    if payment_method:
        await _check_payment_method(db_name, payment_method)
    quote = await _db(db_name)["commerce_checkout_quotes"].find_one({"_id": payload["quoteId"], "tenantId": tenant_id})
    if not quote:
        raise NotFoundError("Checkout quote was not found")
    if quote.get("checksum") != payload["quoteChecksum"]:
        raise ConflictError("Checkout quote checksum does not match")
    if str(quote.get('userId')) != str(user_id):
        raise NotFoundError('Checkout quote was not found for this customer')
    from app.services.commerce_offline import resolve_fulfillment, validate_payment, order_options
    fulfillment = await resolve_fulfillment(_db(db_name), quote, contact=quote.get('pickupContact'))
    if not payment_method:
        defaults = await order_options(_db(db_name))
        payment_method = str(defaults['defaultPaymentMethods'][fulfillment['fulfillmentMethod']] or '').strip().lower()
        await _check_payment_method(db_name, payment_method)
    is_cash_on_delivery = await validate_payment(db_name, payment_method, tenant_id)
    if fulfillment['fulfillmentMethod'] == 'pickup' and fulfillment.get('pickupLocation') != quote.get('pickupLocation'):
        raise ConflictError('Pickup location changed. Review checkout again.')
    quote_expires_at = _utc_datetime(quote.get("expiresAt"))
    if quote.get("status") != "active" or quote_expires_at is None or quote_expires_at <= datetime.now(UTC):
        # Allow resuming or switching payment method if the quote converted to a pending, uncompleted order
        existing_order = None
        if quote.get("status") == "converted":
            if quote.get("orderId"):
                order_id_raw = quote["orderId"]
                existing_order = await _db(db_name)["commerce_orders"].find_one({"_id": order_id_raw})
                if not existing_order and ObjectId.is_valid(str(order_id_raw)):
                    existing_order = await _db(db_name)["commerce_orders"].find_one({"_id": ObjectId(str(order_id_raw))})
            if not existing_order:
                existing_order = await _db(db_name)["commerce_orders"].find_one({"sourceQuoteId": payload["quoteId"]})

        if existing_order and existing_order.get("status") in {"pending_payment", "payment_failed"} and existing_order.get("paymentStatus") in {"pending", "failed"}:
            is_cash_on_delivery = payment_method in {"cod", "cash_on_delivery", "cash"}

            bp = await _db(db_name)["business_blueprints_v2"].find_one({})
            from app.services.features.resolver import is_feature_enabled
            from app.services.features.registry import (
                FEATURE_ONLINE_PAYMENTS,
                FEATURE_COD_PAYMENT,
                FEATURE_INVENTORY_STOCK,
            )
            if is_cash_on_delivery:
                if not is_feature_enabled(FEATURE_COD_PAYMENT, bp, tenant_id=tenant_id):
                    raise ValidationError("Cash on Delivery (COD) payment is currently disabled for this store.")
            else:
                if not is_feature_enabled(FEATURE_ONLINE_PAYMENTS, bp, tenant_id=tenant_id):
                    raise ValidationError("Online payment gateways are currently disabled for this store.")
            now = datetime.now(UTC)
            if is_cash_on_delivery:
                from app.services.commerce_order_state import transition_order_status, set_payment_status
                order_id = str(existing_order["_id"])
                actor = {"type": "system", "id": "checkout-offline-switch"}
                # A failed online attempt released its reservation. Reacquire
                # stock before accepting cash; insufficient stock leaves it failed.
                reservations = await reserve_order_inventory(
                    db_name=db_name, tenant_id=tenant_id, order_id=order_id,
                    items=existing_order.get("items") or [],
                )
                if existing_order.get("status") == "payment_failed":
                    await transition_order_status(
                        db_name, order_id, "pending_payment", actor,
                        reason="Customer switched failed online payment to cash",
                        extra_updates={"inventory_reserved": bool(reservations)},
                    )
                await set_payment_status(
                    db_name, order_id, "pending", actor,
                    reason="Cash remains unpaid until collection",
                )
                consumed = await consume_order_inventory(
                    db_name=db_name, tenant_id=tenant_id, order_id=order_id,
                )
                updated_order = await transition_order_status(
                    db_name, order_id, "confirmed", actor,
                    reason=f"Customer {user_id or session_id or 'customer'} selected cash payment",
                    extra_updates={
                        "paymentMethod": payment_method,
                        "inventory_reserved": False,
                        "inventory_consumed": consumed > 0,
                    },
                )
                await commerce_cart.complete_cart(
                    db_name,
                    session_id,
                    user_id,
                    order_id=str(existing_order["_id"]),
                )
                response = _public(updated_order)
                await _claim_idempotency(db_name, "order", idempotency_key, request_hash)
                await _finish_idempotency(db_name, "order", idempotency_key, response)
                return response
            else:
                if existing_order.get("paymentMethod") != payment_method:
                    await _db(db_name)["commerce_orders"].update_one(
                        {"_id": existing_order["_id"]},
                        {
                            "$set": {
                                "paymentMethod": payment_method,
                                "updatedAt": now,
                            }
                        }
                    )
                updated_order = await _db(db_name)["commerce_orders"].find_one({"_id": existing_order["_id"]})
                response = _public(updated_order)
                await _claim_idempotency(db_name, "order", idempotency_key, request_hash)
                await _finish_idempotency(db_name, "order", idempotency_key, response)
                return response

        raise ConflictError("Checkout quote has expired or was already used")
    items = await _current_items(db_name, session_id, user_id)
    if _cart_fingerprint(items) != quote.get("cartFingerprint"):
        raise ConflictError("Cart changed after the quote; calculate checkout again")
    claimed = await _claim_idempotency(db_name, "order", idempotency_key, request_hash)
    if claimed:
        return claimed
    now = datetime.now(UTC)
    order_id = str(ObjectId())
    pricing = quote["pricing"]
    is_cash_on_delivery = payment_method in {"cod", "cash_on_delivery", "cash"}
    order_items = [
        {**item, "orderLineId": str(ObjectId())}
        for item in quote["items"]
    ]
    import hashlib
    import hmac
    order_token = hmac.new(
        key=str(tenant_id).encode(),
        msg=f"{order_id}:{now.isoformat()}".encode(),
        digestmod=hashlib.sha256,
    ).hexdigest()[:32]
    order = {
        "_id": order_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "customer_id": user_id,
        "guestSessionId": session_id if not user_id else None,
        "sessionId": session_id,
        "orderAccessToken": order_token,
        "orderNumber": f"ORD-{order_id[-8:].upper()}",
        "order_number": f"ORD-{order_id[-8:].upper()}",
        "sourceQuoteId": payload["quoteId"],
        "idempotencyKey": idempotency_key,
        "items": order_items,
        "email": quote["email"],
        "shippingAddress": quote["shippingAddress"],
        "billingAddress": quote["billingAddress"],
        "shippingMethod": quote["shippingMethod"],
        **fulfillment,
        "couponCode": quote.get("couponCode") or quote.get("coupon_code"),
        "coupon_code": quote.get("couponCode") or quote.get("coupon_code"),
        "couponId": None,
        "coupon_id": None,
        "coupon": None,
        "pricing": pricing,
        "notes": quote.get("note"),
        "currency": pricing["currency"],
        "total": pricing.get("total") or round(pricing["totalMinor"] / 100.0, 2),
        "totalAmount": pricing.get("total") or round(pricing["totalMinor"] / 100.0, 2),
        "subtotal": pricing.get("subtotal") or round(pricing["subtotalMinor"] / 100.0, 2),
        "subtotal_minor": pricing["subtotalMinor"],
        "discount_minor": pricing["discountMinor"],
        "discountAmount": round(int(pricing.get("discountMinor", 0)) / 100, 2),
        "shipping_minor": pricing["shippingMinor"],
        "tax_minor": pricing["taxMinor"],
        "tax_inclusive": pricing.get("taxInclusive", False),
        "total_minor": pricing["totalMinor"],
        "paid_minor": 0,
        "refunded_minor": 0,
        "balance_minor": pricing["totalMinor"],
        "paymentMethod": payment_method,
        # State machine: COD placed as confirmed; online payment placed as pending_payment
        "status": "confirmed" if is_cash_on_delivery else "pending_payment",
        "paymentStatus": "pending",
        "fulfillmentStatus": "unfulfilled",
        "statusHistory": [
            {
                "field": "status",
                "from": None,
                "to": "confirmed" if is_cash_on_delivery else "pending_payment",
                "actor_type": "system",
                "actor_id": str(user_id or session_id or "system"),
                "reason": "Order placed (COD)" if is_cash_on_delivery else "Order placed (Online payment)",
                "at": now.isoformat(),
            }
        ],
        # Fulfilment allocation is claimed atomically against these counters.
        # Cart line identifiers contain no dots and are safe Mongo field keys.
        "fulfillmentAllocatedQuantities": {
            str(item["orderLineId"]): 0 for item in order_items
        },
        "createdAt": now,
        "updatedAt": now,
    }
    order_inserted = False
    try:
        try:
            await _db(db_name)["commerce_orders"].create_index(
                [("tenant_id", 1), ("idempotencyKey", 1)],
                unique=True,
                sparse=True,
                name="storefront_order_idempotency_unique"
            )
        except Exception:
            pass
        reservations = await reserve_order_inventory(
            db_name=db_name, tenant_id=tenant_id, order_id=order_id, items=quote["items"]
        )
        order["inventory_reserved"] = bool(reservations) and not is_cash_on_delivery
        order["inventory_consumed"] = bool(reservations) and is_cash_on_delivery
        order["inventoryReservationIds"] = [row["id"] for row in reservations]
        redeemed_coupon = await _redeem_coupon(
            db_name=db_name,
            code=quote.get("couponCode") or quote.get("coupon_code"),
            order_id=order_id,
            identity=str(user_id or quote.get("email") or session_id).lower(),
            discount_minor=int(pricing.get("discountMinor", 0)),
            shared_snapshot=quote.get("businessCoupon"),
            free_shipping=bool(quote.get("couponFreeShipping") or (quote.get("shippingMethod") == "coupon-free-shipping")),
        )
        if redeemed_coupon:
            order["couponId"] = redeemed_coupon["id"]
            order["coupon_id"] = redeemed_coupon["id"]
            order["couponCode"] = redeemed_coupon["code"]
            order["coupon_code"] = redeemed_coupon["code"]
            order["coupon"] = {
                "id": redeemed_coupon["id"],
                "code": redeemed_coupon["code"],
                "description": redeemed_coupon.get("description", ""),
                "source": redeemed_coupon.get("source", "commerce_coupon"),
                "revision": redeemed_coupon.get("revision"),
                "discountType": redeemed_coupon.get("discount_type", "fixed"),
                "discount_type": redeemed_coupon.get("discount_type", "fixed"),
                "discountValue": redeemed_coupon.get("discount_value", 0),
                "discountAmount": round(int(pricing.get("discountMinor", 0)) / 100, 2),
                "discountMinor": int(pricing.get("discountMinor", 0)),
                "freeShipping": redeemed_coupon.get("free_shipping", False),
            }
        await _db(db_name)["commerce_orders"].insert_one(order)
        order_inserted = True
        if is_cash_on_delivery:
            consumed = await consume_order_inventory(
                db_name=db_name,
                tenant_id=tenant_id,
                order_id=order_id,
            )
            if reservations and consumed < 1:
                raise ConflictError("COD order was placed without a consumable inventory reservation")
            await commerce_cart.complete_cart(
                db_name,
                session_id,
                user_id,
                order_id=order_id,
            )
            try:
                from app.services.commerce_order_emails import trigger_order_email
                trigger_order_email(db_name, order, "order_confirmed")
            except Exception as email_exc:
                logger.warning("Failed to trigger order confirmation email for COD placement: %s", email_exc)
        await _db(db_name)["commerce_checkout_quotes"].update_one({"_id": quote["_id"]}, {"$set": {"status": "converted", "orderId": order_id, "convertedAt": now}})
        response = _public(order)
        await _finish_idempotency(db_name, "order", idempotency_key, response)
        return response
    except Exception:
        # Keep the claim in `processing`: retrying must never duplicate a
        # possibly-created order. Operations can reconcile the durable claim.
        if not order_inserted:
            await release_order_inventory(
                db_name=db_name, tenant_id=tenant_id, order_id=order_id, reason="order_creation_failed"
            )
            await _release_coupon_redemption(db_name=db_name, order_id=order_id)
        raise


async def create_payment_intent(*, db_name: str, tenant_id: str, idempotency_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    request_hash = _json_hash(payload)
    existing = await _idempotent_result(db_name, "payment-intent", idempotency_key, request_hash)
    if existing:
        return existing
    oid_clause = [{"_id": payload["orderId"]}]
    if ObjectId.is_valid(payload["orderId"]):
        oid_clause.append({"_id": ObjectId(payload["orderId"])})
    order_filter = {"$or": oid_clause}
    if tenant_id:
        order_filter["tenant_id"] = tenant_id
    order = await _db(db_name)["commerce_orders"].find_one(order_filter)
    if not order:
        raise NotFoundError("Order was not found")

    provider = payload['provider'].lower()
    is_manual = await is_enabled_manual_payment_method(db_name, provider)
    credentials = None
    if not is_manual:
        credentials = await get_provider_details(db_name, provider)
        if not credentials or not credentials.get('enabled'):
            raise ValidationError('The selected payment provider is not enabled.')
        missing = _missing_provider_credentials(provider, credentials)
        if missing:
            raise ValidationError(f"Payment provider '{provider}' is enabled but missing required server credentials: {', '.join(missing)}")
        get_gateway(provider, credentials)  # Validate the adapter before closing edits.
    from app.services.commerce_operator_orders import claim_payment_snapshot
    order = await claim_payment_snapshot(_db(db_name), order)
    order_status = str(order.get("status") or "")
    if order_status in {"cancelled", "completed"}:
        raise ConflictError(f"Cannot create payment intent for order in terminal status '{order_status}'")
    if str(order.get("paymentStatus") or "").lower() in {"paid", "refunded"}:
        raise ConflictError("Order is already paid")

    if order_status == "payment_failed":
        from app.services.commerce_inventory import reserve_order_inventory
        try:
            reservations = await reserve_order_inventory(
                db_name=db_name,
                tenant_id=str(order.get("tenant_id") or tenant_id or ""),
                order_id=str(order["_id"]),
                items=order.get("items") or [],
            )
        except ConflictError as exc:
            raise ConflictError(
                f"Cannot retry payment: stock is no longer available ({str(exc)})"
            ) from exc

        from app.services.commerce_order_state import transition_order_status, set_payment_status
        actor_id = str(order.get("customer_id") or order.get("user_id") or "customer")
        await transition_order_status(
            db_name=db_name,
            order_id=str(order["_id"]),
            to_status="pending_payment",
            actor={"type": "customer", "id": actor_id},
            reason="Customer initiated payment retry",
            extra_updates={"inventory_reserved": bool(reservations)},
        )
        await set_payment_status(
            db_name=db_name,
            order_id=str(order["_id"]),
            to_status="pending",
            actor={"type": "customer", "id": actor_id},
            reason="Reset payment status for retry",
        )
        order = await _db(db_name)["commerce_orders"].find_one({"$or": oid_clause})

    amount_minor = int(order.get("total_minor") or int(float((order.get("pricing") or {}).get("total") or 0) * 100))
    currency = str(order.get("currency") or "INR")

    provider = payload["provider"].lower()
    is_manual = await is_enabled_manual_payment_method(db_name, provider)
    intent_id = str(ObjectId())
    intent: dict[str, Any] = {
        "_id": intent_id,
        "tenantId": tenant_id,
        "orderId": payload["orderId"],
        "provider": provider,
        "idempotencyKey": idempotency_key,
        "amountMinor": amount_minor,
        "currency": currency,
        "status": "requires_confirmation" if is_manual else "requires_payment_method",
        "createdAt": datetime.now(UTC),
    }
    credentials = None
    if not is_manual:
        try:
            credentials = await get_provider_details(db_name, provider)
        except Exception:
            credentials = None

    claimed = await _claim_idempotency(db_name, "payment-intent", idempotency_key, request_hash)
    if claimed:
        return claimed
    try:
        if not is_manual:
            if credentials and credentials.get("enabled"):
                if not credentials.get("apiSecret") and not credentials.get("clientSecret"):
                    secret_name = "clientSecret" if provider == "paypal" else "apiSecret"
                    raise ValidationError(
                        f"Payment provider '{provider}' is enabled but missing required server credentials: {secret_name}"
                    )
                try:
                    gateway = get_gateway(provider, credentials)
                    result = await gateway.create_order(CreateOrderInput(
                        amount=amount_minor,
                        currency=currency,
                        internal_order_id=order.get("orderNumber") or str(order.get("_id")),
                        customer_email=order.get("email", ""),
                    ))
                    public_key = credentials.get("publicKey") or credentials.get("apiKey") or credentials.get("clientId")
                    api_login_id = credentials.get("apiLoginId") or credentials.get("loginId")
                    intent.update({
                        "gatewayOrderId": result.gateway_order_id,
                        "providerData": result.gateway_order_data,
                        "publicKey": public_key,
                        "apiLoginId": api_login_id,
                        "key": public_key,
                        "clientKey": public_key,
                        "testMode": credentials.get("testMode", True),
                    })
                except Exception as exc:
                    if provider == "authorizenet":
                        logger.exception("Authorize.Net order creation failed")
                        raise ValidationError(f"Authorize.Net initialization failed: {str(exc)}") from exc
                    raise ValidationError('Payment provider initialization failed. No payment success was recorded.') from exc
            else:
                raise ValidationError('The selected payment provider is not enabled.')
        try:
            await _db(db_name)["commerce_payment_intents"].create_index(
                [("tenantId", 1), ("idempotencyKey", 1)],
                unique=True,
                sparse=True,
                name="payment_intent_idempotency_unique"
            )
        except Exception:
            pass
        await _db(db_name)["commerce_payment_intents"].insert_one(intent)
        response = _public(intent)
        await _finish_idempotency(db_name, "payment-intent", idempotency_key, response)
        return response
    except Exception:
        # Preserve the processing claim if an external provider may already
        # have accepted the request; reconciliation is safer than duplication.
        raise
