import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import logging
from typing import Any
from uuid import uuid4

from bson import ObjectId
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.services import commerce_cart
from app.services.commerce_store_settings import resolve_shipping_origin, enforce_destinations, provider_key
from app.services.commerce_order_state import (
    recompute_fulfillment_status,
    transition_order_status,
)
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.utils.shipping.base import (
    CreateLabelInput,
    PushOrderInput,
    RateQuoteInput,
)
from app.utils.shipping.registry import (
    get_shipping_gateway,
    get_shipping_provider,
    supported_shipping_providers,
)

logger = logging.getLogger("commerce.shipping")

RATE_TTL_MINUTES = 15


def _db(db_name: str):
    return get_runtime_motor_database(get_settings(), database_name=db_name)


def _to_object_id(val: Any) -> Any:
    if isinstance(val, ObjectId):
        return val
    try:
        return ObjectId(str(val))
    except Exception:
        return val


def _order_filter(order_id: Any) -> dict[str, Any]:
    oid = _to_object_id(order_id)
    return {
        "$or": [
            {"_id": oid},
            {"_id": str(order_id)},
            {"id": str(order_id)},
            {"orderNumber": str(order_id)},
        ]
    }


def _decrypt(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return value
    try:
        return Fernet("z0lI1j4f2G5A4uXzM8x2nJ6V9kQ0cR7wYp3Fh8sTgUQ=").decrypt(value.encode()).decode()
    except Exception:
        return value


async def _shipping_config(db_name: str) -> dict[str, Any]:
    database = _db(db_name)
    v2 = await database["business_blueprints_v2"].find_one({"document_key": "blueprint"}) or await database["business_blueprints_v2"].find_one({}) or {}
    canonical = (((v2.get("payload") or v2).get("verticals") or {}).get("commerce") or {}).get("configuration", {}).get("shipping")
    if not isinstance(canonical, dict):
        return {}
    merged = dict(canonical)
    if "providers" in canonical and isinstance(canonical["providers"], list):
        merged["providers"] = [
            {**row, "testMode": str(row.get("mode") or "test") != "live"}
            for row in canonical["providers"]
            if isinstance(row, dict)
        ]
    for row in merged.get("providers", []):
        if isinstance(row, dict) and row.get("credentialEnvelope"):
            row["_credentialTenantId"] = (v2.get("tenant") or {}).get("id")
    return merged


def _test_mode(row):
    return bool(row["testMode"]) if "testMode" in row else str(row.get("mode") or "test").lower() != "live"


def _credentials(provider: dict[str, Any]) -> dict[str, Any]:
    if provider.get('credentialState')=='staged':
        raise ValidationError('Provider credentials are staged and require verification before activation.')
    if provider.get('credentialEnvelope'):
        from app.services.commerce_connection_verification import current_verification, SECRET_FIELDS
        from app.services.commerce_gateway_credentials import decrypt_staged_credentials
        key=provider_key(provider.get('provider') or provider.get('providerKey') or provider.get('id'))
        mode='test' if _test_mode(provider) else 'live'
        check=current_verification('shipping',key,mode,provider)
        if provider.get('credentialState')!='verified' or not provider.get('enabled') or not check or check['status']!='verified':
            raise ValidationError('Verify and enable the saved shipping connection first.')
        values=decrypt_staged_credentials(provider.get('_credentialTenantId'),'shipping',key,mode,provider)
        provider={**{field:value for field,value in provider.items() if field not in SECRET_FIELDS},**values}
    secret_fields = {
        "apiToken", "apiKey", "apiSecret", "clientId", "clientSecret", "accessToken",
        "username", "password", "accountNumber", "webhookSecret",
    }
    result = dict(provider)
    result["testMode"] = _test_mode(provider)
    for field in secret_fields:
        if field in result:
            result[field] = _decrypt(result[field])
    result.setdefault("clientId", _decrypt(result.get("username")))
    result.setdefault("clientSecret", _decrypt(result.get("password")))
    result.setdefault("apiKey", _decrypt(result.get("apiToken")))
    provider_id = str(result.get("providerKey") or result.get("provider") or result.get("id") or "").lower()
    if provider_id == "ups":
        result.setdefault("accountNumber", _decrypt(result.get("apiToken")))
    selected_url = result.get("sandboxUrl") if result.get("testMode", True) else result.get("productionUrl")
    if provider_id == "ups" and selected_url:
        result.setdefault("baseUrl", selected_url)
    elif selected_url:
        result.setdefault("rateUrl", selected_url)
    return result


def _find_provider_config(config: dict[str, Any], provider_id: str) -> dict[str, Any] | None:
    rows = config.get("providers") or config.get("carriers") or []
    if isinstance(config, list):
        rows = config
    target = provider_key(provider_id)
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_id = provider_key(row.get("providerKey") or row.get("provider") or row.get("id"))
        if row_id == target:
            return row
    return None


def _fingerprint(items: list[dict[str, Any]]) -> str:
    value = [
        [item.get("productId"), item.get("variantId"), item.get("quantity"), item.get("weightGrams")]
        for item in items
    ]
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _packages(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    weight = sum(max(0, int(row.get("weightGrams") or 0)) * int(row.get("quantity") or 0) for row in items)
    if weight <= 0:
        raise ValidationError("Catalog shipping weight is required before carrier rates can be calculated")
    return [{"weightGrams": weight, "dimensionsMm": {}, "itemCount": sum(int(row.get("quantity") or 0) for row in items)}]


async def list_provider_status(db_name: str) -> list[dict[str, Any]]:
    config = await _shipping_config(db_name)
    rows = config.get("providers") or config.get("carriers") or []
    capabilities = supported_shipping_providers()
    configured = {
        str(row.get("providerKey") or row.get("provider") or row.get("id", "")).lower(): row
        for row in rows
        if isinstance(row, dict)
    }
    return [
        {
            "id": provider,
            "enabled": bool(configured.get(provider, {}).get("enabled", False)),
            "testMode": _test_mode(configured.get(provider, {})),
            "capabilities": list(caps),
            "configured": bool(configured.get(provider)),
        }
        for provider, caps in capabilities.items()
    ]


# ---------------------------------------------------------------------------
# ShipStation Test Connection (harmless read)
# ---------------------------------------------------------------------------
async def test_shipstation_connection(db_name: str) -> dict[str, Any]:
    config = await _shipping_config(db_name)
    match = _find_provider_config(config, "shipstation")
    if not match:
        raise ValidationError("ShipStation not configured for this tenant")
    creds = _credentials(match)
    if not creds.get("apiKey") and not creds.get("api_key") and not creds.get("apiToken") and not creds.get("username"):
        raise ValidationError("ShipStation not configured for this tenant")
    provider = get_shipping_provider("shipstation", creds)
    return await getattr(provider, "test_connection")()


# ---------------------------------------------------------------------------
# Checkout Quotes (Existing Flow)
# ---------------------------------------------------------------------------
async def quote_rates(
    *, db_name: str, tenant_id: str, session_id: str, user_id: str | None,
    destination: dict[str, Any], requested_currency: str | None,
) -> dict[str, Any]:
    cart = await commerce_cart.get_or_create_cart(db_name, session_id, user_id)
    if not cart.get("items"):
        raise ValidationError("The cart is empty")
    items = [await commerce_cart.canonical_cart_item(db_name, row) for row in cart["items"]]
    currencies = {str(row.get("currency") or "INR").upper() for row in items}
    if len(currencies) != 1:
        raise ValidationError("A shipping quote cart must use one currency")
    currency = currencies.pop()
    if requested_currency and requested_currency.upper() != currency:
        raise ValidationError("Requested shipping currency does not match the cart")

    config = await _shipping_config(db_name)
    providers = config.get("providers") or config.get("carriers") or []
    providers = [row for row in providers if isinstance(row, dict) and row.get("enabled")]
    if not providers:
        raise ValidationError("No shipping carrier is enabled for this tenant")
    enforce_destinations({'shipping':config},destination)
    origin = await resolve_shipping_origin(_db(db_name), config)

    request = RateQuoteInput(origin=origin, destination=destination, packages=_packages(items), currency=currency)
    fingerprint = _fingerprint(items)
    now = datetime.now(UTC)
    rates: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    collection = _db(db_name)["commerce_shipping_rate_quotes"]
    await collection.create_index("expiresAt", expireAfterSeconds=0, name="shipping_rate_ttl")
    for provider in providers:
        provider_id = str(provider.get("providerKey") or provider.get("provider") or provider.get("id", "")).lower()
        try:
            gateway = get_shipping_gateway(provider_id, _credentials(provider))
            quoted = await gateway.get_rates(request)
            for rate in quoted:
                rate_id = str(uuid4())
                document = {
                    "_id": rate_id, "tenantId": tenant_id, "sessionId": session_id, "userId": user_id,
                    "cartFingerprint": fingerprint, "provider": rate.provider,
                    "serviceCode": rate.service_code, "serviceName": rate.service_name,
                    "amountMinor": rate.amount_minor, "currency": rate.currency,
                    "estimatedDays": rate.estimated_days, "destination": destination,
                    "createdAt": now, "expiresAt": now + timedelta(minutes=RATE_TTL_MINUTES),
                }
                await collection.insert_one(document)
                rates.append({key: value for key, value in document.items() if key not in {"sessionId", "userId", "cartFingerprint", "destination"}} | {"id": rate_id})
        except Exception as exc:
            errors.append({"provider": provider_id, "message": str(exc)})
    if not rates and errors:
        raise ValidationError("Carrier rate calculation failed: " + "; ".join(row["provider"] for row in errors))
    return {"rates": rates, "providerErrors": errors, "expiresInSeconds": RATE_TTL_MINUTES * 60}


async def resolve_rate(
    *, db_name: str, rate_id: str, session_id: str, user_id: str | None,
    items: list[dict[str, Any]], destination: dict[str, Any], currency: str,
) -> dict[str, Any]:
    rate = await _db(db_name)["commerce_shipping_rate_quotes"].find_one({"_id": rate_id})
    if not rate:
        raise NotFoundError("Shipping rate was not found")
    if rate.get("expiresAt") <= datetime.now(UTC):
        raise ValidationError("Shipping rate has expired")
    owns_rate = rate.get("userId") == user_id if user_id else rate.get("sessionId") == session_id and not rate.get("userId")
    if not owns_rate:
        raise ValidationError("Shipping rate does not belong to this checkout")
    if rate.get("cartFingerprint") != _fingerprint(items):
        raise ValidationError("Cart changed after shipping rates were calculated")
    if rate.get("destination") != destination or str(rate.get("currency", "")).upper() != currency.upper():
        raise ValidationError("Shipping destination or currency changed after rate calculation")
    return rate


# ---------------------------------------------------------------------------
# Mode A: Order Rate Quoting for Operator
# ---------------------------------------------------------------------------
async def get_order_shipping_rates(
    *, db_name: str, order_id: str, packages: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    database = _db(db_name)
    order = await database["commerce_orders"].find_one(_order_filter(order_id))
    if not order:
        raise NotFoundError(f"Order '{order_id}' not found")
    if order.get('fulfillmentMethod') == 'pickup':
        raise ValidationError('Self-pickup orders do not use courier rates or labels.')

    dest = order.get("shippingAddress") or {}
    config = await _shipping_config(db_name)
    origin = await resolve_shipping_origin(_db(db_name), config)

    if not packages:
        items = order.get("items") or []
        total_weight = sum(int(item.get("weightGrams") or 200) * int(item.get("quantity") or 1) for item in items)
        packages = [{
            "weightGrams": max(100, total_weight),
            "dimensionsCm": (25, 20, 10),
        }]

    req = RateQuoteInput(
        origin=origin,
        destination=dest,
        packages=packages,
        currency=str(order.get("currency") or "USD"),
    )

    match = _find_provider_config(config, "shipstation")
    if not match or not match.get("enabled"):
        # Check primary or fallback to any enabled provider
        rows = config.get("providers") or []
        match = next((r for r in rows if isinstance(r, dict) and r.get("enabled")), None)
    if not match:
        raise ValidationError("No shipping provider is enabled for this tenant")

    provider_id = str(match.get("providerKey") or match.get("provider") or match.get("id") or "shipstation").lower()
    provider = get_shipping_provider(provider_id, _credentials(match))
    rates = await provider.get_rates(req)

    rates_sorted = sorted(
        rates,
        key=lambda r: (
            0 if "usps" in str(getattr(r, "carrier_id", "") or (r.raw or {}).get("carrier_code", "")).lower() else 1,
            r.amount_minor,
        )
    )

    return {
        "orderId": order_id,
        "provider": provider_id,
        "rates": [
            {
                "rateId": r.rate_id,
                "carrierId": r.carrier_id,
                "carrierCode": (r.raw or {}).get("carrier_code") or r.carrier_id,
                "carrierName": (r.raw or {}).get("carrier_friendly_name") or (r.raw or {}).get("carrier_code") or r.carrier_id,
                "serviceCode": r.service_code,
                "serviceName": r.service_name,
                "amountMinor": r.amount_minor,
                "totalAmount": round(r.amount_minor / 100.0, 2),
                "currency": r.currency,
                "estimatedDays": r.estimated_days,
                "isTestSupported": "usps" in str((r.raw or {}).get("carrier_code") or r.carrier_id).lower(),
            }
            for r in rates_sorted
        ],
    }


# ---------------------------------------------------------------------------
# Mode A: Buy Shipping Label (Idempotent + Locked)
# ---------------------------------------------------------------------------
async def buy_shipping_label(
    *,
    db: Session,
    tenant_slug: str,
    db_name: str,
    order_id: str,
    fulfillment_id: str | None = None,
    rate_id: str | None = None,
    carrier_id: str | None = None,
    service_code: str | None = None,
    weight_grams: int | None = None,
    dimensions_cm: tuple[int, int, int] | None = None,
    idempotency_key: str | None = None,
    actor_user_id: str = "operator",
) -> dict[str, Any]:
    database = _db(db_name)
    order = await database["commerce_orders"].find_one(_order_filter(order_id))
    if not order:
        raise NotFoundError(f"Order '{order_id}' not found")
    if order.get('fulfillmentMethod') == 'pickup':
        raise ValidationError('Self-pickup orders do not use courier rates or labels.')

    order_status = str(order.get("status") or "")
    if order_status not in {"confirmed", "processing", "placed"}:
        raise ConflictError(f"Cannot buy label for order in status '{order_status}'")

    # 1. Idempotency Check
    if idempotency_key:
        existing_shipment = await database["commerce_shipments"].find_one({
            "idempotency_key": idempotency_key
        })
        if existing_shipment:
            return {
                "id": str(existing_shipment["_id"]),
                "shipmentId": str(existing_shipment["_id"]),
                "labelId": existing_shipment.get("label_id"),
                "carrier": existing_shipment.get("carrier"),
                "serviceLevel": existing_shipment.get("service_level"),
                "trackingNumber": existing_shipment.get("tracking_number"),
                "labelDownloadUrl": existing_shipment.get("label_download_url"),
                "status": existing_shipment.get("status"),
                "idempotentReplay": True,
            }

    config = await _shipping_config(db_name)
    preferred = _find_provider_config(config, "shipstation")
    match = preferred if preferred and preferred.get("enabled") else next((row for row in config.get("providers", []) if isinstance(row, dict) and row.get("enabled")), None)
    if not match: raise ValidationError("No shipping provider is enabled for this tenant")
    origin = await resolve_shipping_origin(database, config)
    provider_id = str(match.get("providerKey") or match.get("provider") or match.get("id") or "").lower()
    creds = _credentials(match)
    if provider_id == "shipstation" and not any(creds.get(key) for key in ("apiKey", "api_key", "apiToken", "username")):
        raise ValidationError("ShipStation credentials are not configured for this tenant")
    provider = get_shipping_provider(provider_id, creds)

    # 2. Find or create fulfillment
    if not fulfillment_id:
        f_doc = await database["commerce_fulfillments"].find_one({
            "order_id": str(order["_id"]),
            "status": {"$in": ["pending_pick", "packed", "unfulfilled"]},
        })
        if not f_doc:
            # Create a full fulfillment for the order
            now_dt = datetime.now(UTC)
            f_oid = ObjectId()
            fulfillment_id = str(f_oid)
            items = order.get("items") or []
            lines = [
                {
                    "_id": ObjectId(),
                    "fulfillment_id": fulfillment_id,
                    "order_line_id": str(item.get("orderLineId") or item.get("_id") or idx),
                    "product_id": str(item.get("productId") or ""),
                    "variant_id": str(item.get("variantId") or ""),
                    "quantity": int(item.get("quantity") or 1),
                    "createdAt": now_dt,
                }
                for idx, item in enumerate(items)
            ]
            await database["commerce_fulfillments"].insert_one({
                "_id": f_oid,
                "order_id": str(order["_id"]),
                "status": "packed",
                "createdAt": now_dt,
                "updatedAt": now_dt,
            })
            if lines:
                await database["commerce_fulfillment_lines"].insert_many(lines)
        else:
            fulfillment_id = str(f_doc["_id"])

    # 3. Lock fulfillment against concurrent double-click
    lock_result = await database["commerce_fulfillments"].update_one(
        {
            "_id": _to_object_id(fulfillment_id),
            "label_purchase_lock": {"$ne": True},
        },
        {"$set": {"label_purchase_lock": True, "label_lock_at": datetime.now(UTC)}},
    )
    if lock_result.matched_count != 1:
        raise ConflictError("Label purchase already in progress for this fulfillment; please wait")

    destination = order.get("shippingAddress") or order.get("shipping_address") or {}

    total_weight = weight_grams or sum(
        int(item.get("weightGrams") or 200) * int(item.get("quantity") or 1)
        for item in (order.get("items") or [])
    )

    label_input = CreateLabelInput(
        order_id=str(order["_id"]),
        order_number=str(order.get("orderNumber") or order.get("order_number") or order["_id"]),
        origin=origin,
        destination=destination,
        packages=[{"weightGrams": total_weight}],
        carrier=carrier_id or "ShipStation",
        carrier_id=carrier_id,
        service_code=service_code or "standard",
        rate_id=rate_id,
        idempotency_key=idempotency_key,
        test_mode=_test_mode(match),
        weight_grams=total_weight,
        dimensions_cm=dimensions_cm or (25, 20, 10),
        currency=str(order.get("currency") or "USD"),
        items=order.get("items") or [],
    )

    try:
        label_res = await provider.create_label(label_input)
    except Exception:
        await database["commerce_fulfillments"].update_one(
            {"_id": _to_object_id(fulfillment_id)},
            {"$unset": {"label_purchase_lock": ""}},
        )
        raise

    # 4. Create authoritative shipment record
    now = datetime.now(UTC)
    shipment_oid = ObjectId()
    shipment_id = str(shipment_oid)

    shipment_doc = {
        "_id": shipment_oid,
        "fulfillment_id": fulfillment_id,
        "order_id": str(order["_id"]),
        "carrier": label_res.carrier,
        "service_level": label_res.service,
        "tracking_number": label_res.tracking_number,
        "label_id": label_res.label_id,
        "label_download_url": label_res.label_download_url,
        "cost_minor": label_res.cost_minor,
        "currency": label_res.currency,
        "idempotency_key": idempotency_key,
        "status": "label_created",
        "shipped_at": now.isoformat(),
        "tracking_events": [
            {
                "status": "label_created",
                "description": f"Shipping label created via {provider.name}",
                "timestamp": now.isoformat(),
            }
        ],
        "metadata_json": label_res.raw,
        "createdAt": now,
        "updatedAt": now,
    }
    await database["commerce_shipments"].insert_one(shipment_doc)

    # 5. Link shipment to fulfillment and release lock
    await database["commerce_fulfillments"].update_one(
        {"_id": _to_object_id(fulfillment_id)},
        {
            "$set": {
                "active_shipment_id": shipment_id,
                "status": "shipped",
                "shipped_at": now.isoformat(),
                "updatedAt": now,
            },
            "$unset": {"label_purchase_lock": ""},
        },
    )

    # 6. Issue invoice on dispatch if not yet issued
    invoice = await database["commerce_invoices"].find_one({"order_id": str(order["_id"])})
    if not invoice:
        try:
            from app.repositories.commerce.orders import issue_order_invoice
            await issue_order_invoice(
                db,
                tenant_slug=tenant_slug,
                db_name=db_name,
                actor_user_id=actor_user_id,
                order_id=str(order["_id"]),
            )
        except Exception as exc:
            logger.warning("Auto invoice issuance on dispatch had exception: %s", exc)

    # 7. Transition order confirmed -> processing on dispatch
    if order_status in {"confirmed", "placed"}:
        try:
            await transition_order_status(
                db_name=db_name,
                order_id=str(order["_id"]),
                to_status="processing",
                actor={"type": "operator", "id": actor_user_id},
                reason="Dispatched: shipping label purchased",
            )
        except Exception as exc:
            logger.warning("Order transition to processing had exception: %s", exc)

    # 8. Recompute fulfillment status
    await recompute_fulfillment_status(db_name=db_name, order_id=str(order["_id"]))

    return {
        "id": shipment_id,
        "shipmentId": shipment_id,
        "fulfillmentId": fulfillment_id,
        "labelId": label_res.label_id,
        "carrier": label_res.carrier,
        "serviceLevel": label_res.service,
        "trackingNumber": label_res.tracking_number,
        "labelDownloadUrl": label_res.label_download_url,
        "costMinor": label_res.cost_minor,
        "status": "label_created",
    }


create_shipping_label = buy_shipping_label


# ---------------------------------------------------------------------------
# Mode A: Void Shipping Label (Allowed before carrier pickup)
# ---------------------------------------------------------------------------
async def void_shipping_label(
    *,
    db: Session,
    tenant_slug: str,
    db_name: str,
    shipment_id: str,
    reason: str = "operator_void",
) -> dict[str, Any]:
    from app.repositories.commerce.shipments import update_shipment_status

    database = _db(db_name)
    shipment = await database["commerce_shipments"].find_one({"_id": _to_object_id(shipment_id)})
    if not shipment:
        raise NotFoundError(f"Shipment '{shipment_id}' not found")

    status = str(shipment.get("status") or "")
    if status not in {"label_created", "shipped"}:
        raise ConflictError(f"Cannot void label in '{status}' status; carrier already picked up package")

    label_id = shipment.get("label_id")
    if label_id:
        config = await _shipping_config(db_name)
        match = _find_provider_config(config, "shipstation")
        if not match:
            raise ValidationError("ShipStation not configured for this tenant")
        provider = get_shipping_provider("shipstation", _credentials(match))
        try:
            await provider.void_label(label_id)
        except Exception as exc:
            logger.warning("ShipStation void_label upstream call: %s", exc)

    res = await update_shipment_status(
        db,
        tenant_slug=tenant_slug,
        db_name=db_name,
        shipment_id=shipment_id,
        status="voided",
        reason=reason,
    )
    return res


# ---------------------------------------------------------------------------
# Mode B: Push Order to ShipStation (Idempotent)
# ---------------------------------------------------------------------------
async def push_order_to_shipstation(
    *, db_name: str, order_id: str
) -> dict[str, Any]:
    database = _db(db_name)
    order = await database["commerce_orders"].find_one(_order_filter(order_id))
    if not order:
        raise NotFoundError(f"Order '{order_id}' not found")

    if bool(order.get("isTest")):
        return {"status": "skipped", "message": "Test orders are not pushed to ShipStation"}

    # Idempotency check: if already has shipstation_order_id
    if order.get("shipstation_order_id"):
        return {
            "status": "already_synced",
            "shipstationOrderId": order.get("shipstation_order_id"),
            "shipstation_order_id": order.get("shipstation_order_id"),
            "syncStatus": order.get("shipstation_sync_status", "synced"),
        }

    config = await _shipping_config(db_name)
    match = _find_provider_config(config, "shipstation")
    if not match or not match.get("enabled"):
        raise ValidationError("ShipStation not configured for this tenant")

    creds = _credentials(match)
    if not creds.get("apiKey") and not creds.get("api_key") and not creds.get("username"):
        raise ValidationError("ShipStation not configured for this tenant")

    provider = get_shipping_provider("shipstation", creds)
    origin = await resolve_shipping_origin(_db(db_name), config)
    destination = order.get("shippingAddress") or order.get("shipping_address") or {}
    items = order.get("items") or []

    push_input = PushOrderInput(
        order_id=str(order["_id"]),
        order_number=str(order.get("orderNumber") or order.get("order_number") or order["_id"]),
        customer={"id": order.get("customer_id") or order.get("user_id"), "email": order.get("email")},
        destination=destination,
        origin=origin,
        items=items,
        payment_method=str(order.get("paymentMethod") or order.get("payment_method") or "card"),
        total_minor=int(order.get("total_minor") or 0),
        currency=str(order.get("currency") or "USD"),
        test_mode=_test_mode(match),
    )

    now = datetime.now(UTC)
    try:
        push_res = await provider.push_order(push_input)
        await database["commerce_orders"].update_one(
            _order_filter(order_id),
            {
                "$set": {
                    "shipstation_order_id": push_res.provider_order_id,
                    "shipstation_sync_status": "synced",
                    "shipstation_synced_at": now.isoformat(),
                    "updatedAt": now,
                },
                "$unset": {"shipstation_sync_error": ""},
            },
        )
        return {
            "status": "synced",
            "shipstationOrderId": push_res.provider_order_id,
            "shipstation_order_id": push_res.provider_order_id,
        }
    except Exception as exc:
        err_msg = str(exc)
        await database["commerce_orders"].update_one(
            _order_filter(order_id),
            {
                "$set": {
                    "shipstation_sync_status": "failed",
                    "shipstation_sync_error": err_msg,
                    "updatedAt": now,
                }
            },
        )
        raise


async def cancel_order_in_shipstation(
    *, db_name: str, order_id: str
) -> dict[str, Any]:
    database = _db(db_name)
    order = await database["commerce_orders"].find_one(_order_filter(order_id))
    if not order or not order.get("shipstation_order_id"):
        return {"cancelled": True, "message": "No ShipStation order to cancel"}

    config = await _shipping_config(db_name)
    match = _find_provider_config(config, "shipstation")
    if not match:
        raise ValidationError("ShipStation not configured for this tenant")

    provider = get_shipping_provider("shipstation", _credentials(match))
    res = await provider.cancel_order(str(order["shipstation_order_id"]))
    if not res.cancelled and "shipped" in res.message.lower():
        now = datetime.now(UTC)
        await database["commerce_orders"].update_one(
            _order_filter(order_id),
            {
                "$set": {
                    "shipstation_cancel_warning": "Order was already marked as shipped in ShipStation. Operator action required.",
                    "updatedAt": now,
                }
            },
        )
    return {"cancelled": res.cancelled, "message": res.message}


# ---------------------------------------------------------------------------
# Refresh Shipment Tracking (Both Modes)
# ---------------------------------------------------------------------------
async def refresh_shipment_tracking(
    *, db: Session, tenant_slug: str, db_name: str, shipment_id: str
) -> dict[str, Any]:
    from app.repositories.commerce.shipments import update_shipment_status

    database = _db(db_name)
    shipment = await database["commerce_shipments"].find_one({"_id": _to_object_id(shipment_id)})
    if not shipment:
        raise NotFoundError(f"Shipment '{shipment_id}' not found")

    tracking_num = shipment.get("tracking_number")
    if not tracking_num:
        raise ValidationError("Shipment does not have a tracking number")

    config = await _shipping_config(db_name)
    provider_name = str(shipment.get("carrier") or "shipstation").lower()
    match = _find_provider_config(config, provider_name) or _find_provider_config(config, "shipstation")
    if not match:
        raise ValidationError("ShipStation not configured for this tenant")

    creds = _credentials(match)
    if not creds.get("apiKey") and not creds.get("api_key") and not creds.get("username"):
        raise ValidationError("ShipStation not configured for this tenant")

    provider = get_shipping_provider(
        str(match.get("providerKey") or match.get("provider") or "shipstation").lower(),
        creds,
    )
    tracking_res = await provider.get_tracking(
        tracking_num,
        carrier_code=shipment.get("carrier"),
        label_id=shipment.get("label_id"),
    )

    reason = "Manual tracking refresh"
    if tracking_res.raw and isinstance(tracking_res.raw, dict):
        sc = tracking_res.raw.get("status_code")
        if str(sc).strip().upper() == "SP":
            reason = "Delivered to pickup point"

    update_res = await update_shipment_status(
        db,
        tenant_slug=tenant_slug,
        db_name=db_name,
        shipment_id=shipment_id,
        status=tracking_res.status,
        description=f"Tracking refreshed: {tracking_res.status}",
        reason=reason,
    )
    return {**update_res, "tracking": tracking_res}


# ---------------------------------------------------------------------------
# ShipStation Webhook Handler (Token Auth + Zero-Trust Re-fetch + Deduplication)
# ---------------------------------------------------------------------------
async def handle_shipstation_webhook(
    *,
    db: Session,
    tenant_slug: str,
    db_name: str,
    raw_body: bytes,
    headers: dict[str, str],
    token: str,
) -> dict[str, Any]:
    from app.repositories.commerce.shipments import update_shipment_status

    database = _db(db_name)
    config = await _shipping_config(db_name)
    match = _find_provider_config(config, "shipstation")
    if not match:
        raise ValidationError("ShipStation not configured for this tenant")

    creds = _credentials(match)
    configured_token = str(creds.get("webhookSecret") or creds.get("webhook_secret") or "").strip()

    # 1. Authenticate token
    if not configured_token or token != configured_token:
        raise ValidationError("Invalid ShipStation webhook token")

    # 2. Parse & Deduplicate
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception:
        payload = {}

    event_id = str(
        payload.get("event_id")
        or payload.get("resource_url")
        or sha256(raw_body).hexdigest()
    )

    webhook_events = database["commerce_shipping_webhook_events"]
    existing = await webhook_events.find_one({"db_name": db_name, "event_id": event_id})
    if existing:
        return {"success": True, "duplicate": True}

    now = datetime.now(UTC)
    await webhook_events.insert_one({
        "db_name": db_name,
        "event_id": event_id,
        "provider": "shipstation",
        "payload": payload,
        "createdAt": now,
    })

    provider = get_shipping_provider("shipstation", creds)

    # 3. Check for v1 SHIP_NOTIFY webhook: resource_url
    resource_url = payload.get("resource_url")
    if resource_url:
        # Zero-trust fetch with our credentials
        if not str(resource_url).startswith("https://ssapi.shipstation.com/"):
            raise ValidationError(f"Untrusted resource_url: {resource_url}")

        fetched = await getattr(provider, "fetch_v1_resource")(str(resource_url))
        shipments_list = fetched.get("shipments") or []
        created_count = 0
        for s_data in shipments_list:
            order_key = str(s_data.get("orderKey") or "")
            tracking_num = str(s_data.get("trackingNumber") or "")
            carrier_code = str(s_data.get("carrierCode") or "ShipStation")
            if not order_key or not tracking_num:
                continue

            order = await database["commerce_orders"].find_one(_order_filter(order_key))
            if not order:
                continue

            existing_s = await database["commerce_shipments"].find_one({"tracking_number": tracking_num})
            if not existing_s:
                f_oid = ObjectId()
                f_id = str(f_oid)
                await database["commerce_fulfillments"].insert_one({
                    "_id": f_oid,
                    "order_id": str(order["_id"]),
                    "status": "shipped",
                    "shipped_at": now.isoformat(),
                    "createdAt": now,
                    "updatedAt": now,
                })
                s_oid = ObjectId()
                await database["commerce_shipments"].insert_one({
                    "_id": s_oid,
                    "fulfillment_id": f_id,
                    "order_id": str(order["_id"]),
                    "carrier": carrier_code,
                    "tracking_number": tracking_num,
                    "status": "in_transit",
                    "shipped_at": now.isoformat(),
                    "tracking_events": [{
                        "status": "in_transit",
                        "description": "Shipment synced from ShipStation SHIP_NOTIFY",
                        "timestamp": now.isoformat(),
                    }],
                    "createdAt": now,
                    "updatedAt": now,
                })
                try:
                    from app.repositories.commerce.orders import issue_order_invoice
                    await issue_order_invoice(
                        db,
                        tenant_slug=tenant_slug,
                        db_name=db_name,
                        actor_user_id="shipstation-webhook",
                        order_id=str(order["_id"]),
                    )
                except Exception:
                    pass

                if str(order.get("status") or "") in {"confirmed", "placed"}:
                    try:
                        await transition_order_status(
                            db_name=db_name,
                            order_id=str(order["_id"]),
                            to_status="processing",
                            actor={"type": "webhook", "id": "shipstation"},
                            reason="Dispatched via ShipStation",
                        )
                    except Exception:
                        pass
                await recompute_fulfillment_status(db_name=db_name, order_id=str(order["_id"]))
                created_count += 1
        return {"success": True, "createdShipments": created_count}

    # 4. Mode A or tracking webhook
    parsed = provider.parse_webhook(raw_body, headers)
    tracking_num = parsed.awb_number or (payload.get("data") or {}).get("tracking_number")
    shipment = None
    if tracking_num:
        shipment = await database["commerce_shipments"].find_one({"tracking_number": tracking_num})
    if not shipment and parsed.internal_order_id:
        shipment = await database["commerce_shipments"].find_one({"order_id": parsed.internal_order_id})

    if not shipment and tracking_num:
        # Create fulfillment and shipment if order exists
        order_key = parsed.internal_order_id or (payload.get("data") or {}).get("external_order_id")
        if order_key:
            order = await database["commerce_orders"].find_one(_order_filter(order_key))
            if order:
                f_oid = ObjectId()
                f_id = str(f_oid)
                await database["commerce_fulfillments"].insert_one({
                    "_id": f_oid,
                    "order_id": str(order["_id"]),
                    "status": "shipped",
                    "shipped_at": now.isoformat(),
                    "createdAt": now,
                    "updatedAt": now,
                })
                s_oid = ObjectId()
                carrier_code = str((payload.get("data") or {}).get("carrier_code") or "ShipStation")
                await database["commerce_shipments"].insert_one({
                    "_id": s_oid,
                    "fulfillment_id": f_id,
                    "order_id": str(order["_id"]),
                    "carrier": carrier_code,
                    "tracking_number": tracking_num,
                    "status": "in_transit",
                    "shipped_at": now.isoformat(),
                    "tracking_events": [{
                        "status": "in_transit",
                        "description": "Shipment synced from ShipStation",
                        "timestamp": now.isoformat(),
                    }],
                    "createdAt": now,
                    "updatedAt": now,
                })
                try:
                    from app.repositories.commerce.orders import issue_order_invoice
                    await issue_order_invoice(
                        db,
                        tenant_slug=tenant_slug,
                        db_name=db_name,
                        actor_user_id="shipstation-webhook",
                        order_id=str(order["_id"]),
                    )
                except Exception:
                    pass

                if str(order.get("status") or "") in {"confirmed", "placed"}:
                    try:
                        await transition_order_status(
                            db_name=db_name,
                            order_id=str(order["_id"]),
                            to_status="processing",
                            actor={"type": "webhook", "id": "shipstation"},
                            reason="Dispatched via ShipStation",
                        )
                    except Exception:
                        pass
                await recompute_fulfillment_status(db_name=db_name, order_id=str(order["_id"]))
                return {"success": True, "createdShipment": True}

    if shipment and tracking_num:
        try:
            authoritative = await provider.get_tracking(
                tracking_num,
                carrier_code=shipment.get("carrier"),
                label_id=shipment.get("label_id"),
            )
            target_status = authoritative.status
        except Exception:
            target_status = "in_transit"

        reason = "ShipStation tracking webhook"
        if (payload.get("data") or {}).get("status_code") == "SP":
            reason = "Delivered to pickup point"

        await update_shipment_status(
            db,
            tenant_slug=tenant_slug,
            db_name=db_name,
            shipment_id=str(shipment["_id"]),
            status=target_status,
            description=f"Webhook update: {target_status}",
            reason=reason,
        )

    return {"success": True, "processed": True}


# ---------------------------------------------------------------------------
# Scheduled Tracking Poller (Every 2 Hours Background Task)
# ---------------------------------------------------------------------------
class ShippingTrackingPoller:
    """Scheduled background worker that polls open shipments across all active tenants
    every 2 hours (7200 seconds) to update tracking and delivery status.
    Runs inside the FastAPI lifespan loop alongside audit_batch_queue.
    """

    def __init__(self, interval_seconds: float = 7200.0):
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    def start(self) -> asyncio.Task[None] | None:
        self._stopped = False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        if self._task is None or self._task.done():
            self._task = loop.create_task(self._poll_loop())
        return self._task

    async def stop(self) -> None:
        self._stopped = True
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _poll_loop(self) -> None:
        from app.core.config import get_settings
        from app.db.redis import acquire_worker_lock, release_worker_lock

        # Brief startup delay so FastAPI finishes booting before the first carrier poll.
        try:
            await asyncio.sleep(min(45.0, self.interval_seconds))
        except asyncio.CancelledError:
            return
        while not self._stopped:
            settings = get_settings()
            lock_key = "kalp:lock:shipping_tracking_poller"
            token = await asyncio.to_thread(
                acquire_worker_lock,
                settings.ops_redis_url,
                lock_key,
                ttl_seconds=max(60, int(self.interval_seconds // 2)),
            )
            if token is not None:
                try:
                    await self.poll_open_shipments()
                except Exception as exc:
                    logger.warning("Scheduled tracking poll error: %s", exc)
                finally:
                    await asyncio.to_thread(release_worker_lock, settings.ops_redis_url, lock_key, token)
            else:
                logger.debug("Skipping tracking poll; another worker holds %s", lock_key)
            try:
                await asyncio.sleep(self.interval_seconds)
            except asyncio.CancelledError:
                break

    @staticmethod
    def _load_active_tenant_dbs(database_url: str) -> list[str]:
        from sqlalchemy import select
        from app.db.models import TenantModel
        from app.db.session import get_session_factory

        session_factory = get_session_factory(database_url)
        with session_factory() as session:
            tenants = session.scalars(
                select(TenantModel.mongo_db_name).where(TenantModel.mongo_db_name.is_not(None))
            ).all()
            return [name for name in tenants if name]

    async def poll_open_shipments(self, db_name: str | None = None) -> dict[str, Any]:
        """Polls open shipments that are not delivered, voided, or returned."""
        from app.core.config import get_settings
        from app.db.session import get_session_factory
        from app.repositories.commerce.shipments import update_shipment_status

        settings = get_settings()
        terminal_statuses = {"delivered", "voided", "returned_to_sender", "cancelled"}

        polled_count = 0
        updated_count = 0

        db_names = [db_name] if db_name else []
        if not db_names:
            try:
                db_names = await asyncio.to_thread(self._load_active_tenant_dbs, settings.database_url)
            except Exception:
                db_names = []

        session_factory = get_session_factory(settings.database_url)
        semaphore = asyncio.Semaphore(5)

        for tenant_db in db_names:
            try:
                database = _db(tenant_db)
                config = await _shipping_config(tenant_db)
                match = _find_provider_config(config, "shipstation")
                if not match or not match.get("enabled"):
                    continue

                provider = get_shipping_provider("shipstation", _credentials(match))
                # Sort by oldest updatedAt first so tenants with >100 open shipments do not starve.
                open_shipments = await database["commerce_shipments"].find({
                    "status": {"$nin": list(terminal_statuses)},
                    "tracking_number": {"$exists": True, "$ne": ""},
                }).sort("updatedAt", 1).to_list(100)

                async def _fetch_one(shipment: dict[str, Any]):
                    async with semaphore:
                        return shipment, await provider.get_tracking(
                            shipment.get("tracking_number"),
                            carrier_code=shipment.get("carrier"),
                            label_id=shipment.get("label_id"),
                        )

                results = await asyncio.gather(
                    *(_fetch_one(s) for s in open_shipments),
                    return_exceptions=True,
                )
                polled_count += len(open_shipments)
                updates: list[tuple[dict[str, Any], str]] = []
                for item in results:
                    if isinstance(item, Exception):
                        logger.debug("Failed tracking poll: %s", item)
                        continue
                    shipment, res = item
                    if res.status and res.status != shipment.get("status"):
                        updates.append((shipment, res.status))

                if updates:
                    with session_factory() as sql_db:
                        for shipment, new_status in updates:
                            try:
                                await update_shipment_status(
                                    sql_db,
                                    tenant_slug="background-poll",
                                    db_name=tenant_db,
                                    shipment_id=str(shipment["_id"]),
                                    status=new_status,
                                    description=f"Scheduled poll: {new_status}",
                                    reason="Scheduled 2-hour tracking poll",
                                )
                                updated_count += 1
                            except Exception as poll_err:
                                logger.debug("Failed shipment status update %s: %s", shipment.get("_id"), poll_err)
            except Exception as tenant_err:
                logger.debug("Error polling tenant %s: %s", tenant_db, tenant_err)

        return {"polled": polled_count, "updated": updated_count}


tracking_poller = ShippingTrackingPoller()

