from datetime import UTC, datetime, timedelta
from typing import Any
import json
import hashlib
from bson import ObjectId
from jose import JWTError, jwt
from app.repositories import commerce as commerce_repository
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.capability_policy import inventory_tracking_enabled


CART_RECOVERY_TTL_DAYS = 30
CART_RECOVERY_TOKEN_TYPE = "commerce_cart_recovery"


def _object_filter(identifier: str) -> dict[str, Any]:
    try:
        return {"_id": ObjectId(identifier)}
    except Exception:
        return {"_id": identifier}


def _minor_amount(value: Any) -> int:
    try:
        return int(round(float(value or 0) * 100))
    except (TypeError, ValueError):
        return 0


def _image_url(product: dict[str, Any]) -> str | None:
    candidates = [product.get("image"), product.get("primaryImage")]
    candidates.extend(product.get("gallery") or [])
    for candidate in candidates:
        if isinstance(candidate, str) and candidate:
            return candidate
        if isinstance(candidate, dict) and candidate.get("url"):
            return str(candidate["url"])
    return None


def _cart_lifecycle(items: list[dict[str, Any]], *, status: str = "active") -> dict[str, Any]:
    now = datetime.now(UTC)
    currencies = {str(item.get("currency") or "INR").upper() for item in items}
    return {
        "status": status,
        "lastActivityAt": now,
        "itemCount": sum(max(0, int(item.get("quantity") or 0)) for item in items),
        "subtotalMinor": sum(
            max(0, int(item.get("unitPriceMinor") or 0)) * max(0, int(item.get("quantity") or 0))
            for item in items
        ),
        "currency": next(iter(currencies)) if len(currencies) == 1 else None,
        "abandonedAt": None,
        "purgeAt": None,
    }


async def _canonicalize_merged_items(db_name: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    canonical: list[dict[str, Any]] = []
    inventory_enabled = await inventory_tracking_enabled(db_name)
    for item in items:
        canonical.append(await canonical_cart_item(db_name, item, inventory_enabled=inventory_enabled))
    return canonical


async def _governed_catalog_price(
    database,
    *,
    product_id: str,
    variant_id: str,
    session=None,
) -> dict[str, Any] | None:
    identity = f"{product_id}:{variant_id or 'default'}"
    sku = await database["catalog_skus"].find_one({
        "legacyIdentity": identity,
        "status": "active",
    }, session=session)
    if not sku:
        return None
    now = datetime.now(UTC)
    revision = await database["commerce_price_revisions"].find_one({
        "skuId": str(sku["_id"]),
        "status": "active",
        "effectiveFrom": {"$lte": now},
        "$or": [{"effectiveTo": None}, {"effectiveTo": {"$gt": now}}],
    }, sort=[("revision", -1)], session=session)
    if not revision:
        return None
    unsupported = [
        charge for charge in revision.get("charges") or []
        if charge.get("kind") != "one_time" or charge.get("calculation") != "flat"
    ]
    if unsupported:
        raise ValidationError(
            "This offering uses recurring, usage, setup, or calculated pricing that "
            "the current one-time checkout does not execute."
        )
    charges = revision.get("charges") or []
    if not charges:
        raise ValidationError("The active governed price revision has no checkout charge.")
    return {
        "offeringId": str(sku["offeringId"]),
        "catalogSkuId": str(sku["_id"]),
        "priceRevisionId": str(revision["_id"]),
        "priceRevisionChecksum": revision.get("checksum"),
        "priceBookId": str(revision["priceBookId"]),
        "currency": revision["currency"],
        "unitPriceMinor": sum(int(charge["amountMinor"]) for charge in charges),
        "resolvedCharges": [
            {
                "code": charge["code"],
                "kind": charge["kind"],
                "calculation": charge["calculation"],
                "amountMinor": int(charge["amountMinor"]),
            }
            for charge in charges
        ],
    }


async def canonical_cart_item(db_name: str, item_data: dict[str, Any], *, inventory_enabled: bool | None = None, session=None, check_stock=True) -> dict[str, Any]:
    """Build a cart line from tenant catalog data; client prices are never retained."""
    product_id = str(item_data.get("productId") or item_data.get("id") or item_data.get("_id") or "")
    if not product_id:
        raise ValidationError("productId is required")
    database = get_runtime_motor_database(get_settings(), database_name=db_name)
    product = await database["commerce_products"].find_one(_object_filter(product_id), session=session)
    if not product:
        raise NotFoundError(f"Product '{product_id}' was not found")
    if product.get("status", "active") != "active" or (product.get("catalogDisplay") or {}).get("hideAddToCart") is True:
        raise ValidationError("This product is not available")

    selected_variant = item_data.get("selectedVariant") if isinstance(item_data.get("selectedVariant"), dict) else {}
    variant_id = str(item_data.get("variantId") or selected_variant.get("id") or selected_variant.get("_id") or "")
    variant: dict[str, Any] | None = None
    if variant_id:
        variant = await database["commerce_variants"].find_one(_object_filter(variant_id), session=session)
        if not variant or str(variant.get("productId")) != str(product.get("_id")):
            raise ValidationError("The selected variant does not belong to this product")
        if variant.get("status", "active") != "active":
            raise ValidationError("This variant is not available")
    else:
        # If no variant explicitly selected, check if product has an active variant (simple product)
        product_variants = await database["commerce_variants"].find(
            {"productId": {"$in": [product["_id"], str(product["_id"])]}, "status": "active"}, session=session
        ).to_list(2)
        if len(product_variants) == 1:
            variant = product_variants[0]
            variant_id = str(variant["_id"])

    quantity = int(item_data.get("quantity", 1))
    if quantity < 1: raise ValidationError('Quantity must be at least one.')
    pricing = product.get("pricing") if isinstance(product.get("pricing"), dict) else {}
    if inventory_enabled is None: inventory_enabled = await inventory_tracking_enabled(db_name)
    stock_tracked = inventory_enabled and pricing.get('trackQuantity') is not False
    available = int((variant or {}).get("stock", 0)) if variant else None
    if check_stock and stock_tracked and available is not None and quantity > available:
        raise ValidationError(f"Only {available} item(s) are available")

    pricing = product.get("pricing") if isinstance(product.get("pricing"), dict) else {}
    governed = await _governed_catalog_price(
        database, product_id=product_id, variant_id=variant_id, session=session
    )
    unit_minor = (
        int(governed["unitPriceMinor"])
        if governed
        else _minor_amount((variant or {}).get("price") if variant else (pricing.get("price") or pricing.get("basePrice") or product.get("price")))
    )
    if unit_minor < 0:
        raise ValidationError("Catalog price is invalid")
    selections = item_data.get("selectedOptions") if isinstance(item_data.get("selectedOptions"), dict) else {}
    item_currency = governed["currency"] if governed else (variant or {}).get("currency") or pricing.get("currency") or product.get("currency")
    if not item_currency:
        bp = await database["business_blueprints_v2"].find_one({}, {"localization": 1})
        item_currency = (bp or {}).get("localization", {}).get("defaultCurrency") or "USD"

    identity = json.dumps([product_id, variant_id or "default", selections], sort_keys=True, separators=(",", ":"))
    return {
        "cartItemId": hashlib.sha256(identity.encode()).hexdigest()[:24],
        "productId": product_id,
        "variantId": variant_id or None,
        "sku": (variant or {}).get("sku") or product.get("sku"),
        "slug": product.get("slug"),
        "name": product.get("name"),
        "variantTitle": (variant or {}).get("title"),
        "image": (variant or {}).get("image") or _image_url(product),
        "currency": item_currency,
        "unitPriceMinor": unit_minor,
        "price": unit_minor / 100,
        "quantity": quantity,
        "stockTracked": stock_tracked,
        "selectedOptions": selections,
        "categoryIds": product.get("categoryIds") or [],
        "weightGrams": int((product.get("shipping") or {}).get("weightGrams") or product.get("weightGrams") or 0),
        "dimensionsMm": (product.get("shipping") or {}).get("dimensionsMm") or product.get("dimensionsMm") or {},
        "pricingSource": "governed_revision" if governed else "legacy_catalog",
        "offeringId": governed.get("offeringId") if governed else None,
        "catalogSkuId": governed.get("catalogSkuId") if governed else None,
        "priceBookId": governed.get("priceBookId") if governed else None,
        "priceRevisionId": governed.get("priceRevisionId") if governed else None,
        "priceRevisionChecksum": governed.get("priceRevisionChecksum") if governed else None,
        "resolvedCharges": governed.get("resolvedCharges", []) if governed else [],
    }

def _invalidate_cart_cache(db_name: str, session_id: str, user_id: str | None):
    pass

async def get_or_create_cart(db_name: str, session_id: str, user_id: str | None = None) -> dict[str, Any]:
    """
    Fetches the cart for the given session and user.
    If user_id is provided, merges the guest cart into the user cart.
    Returns the final items and a flag if the session cookie should be cleared.
    """
    # 1. Fetch guest cart
    guest_cart = await commerce_repository.get_cart_by_session_id(db_name, session_id)
    clear_session_cookie = False
    
    if not user_id:
        if guest_cart and guest_cart.get("status") == "abandoned":
            guest_cart = await commerce_repository.update_cart(
                db_name,
                guest_cart["id"],
                {**_cart_lifecycle(guest_cart.get("items", []), status="recovered"), "recoveredAt": datetime.now(UTC)},
            )
        return {"items": guest_cart.get("items", []) if guest_cart else [], "clear_session_cookie": False}
    
    # 2. Handle user-specific logic
    user_cart = await commerce_repository.get_cart_by_user_id(db_name, user_id)
    
    final_cart = None
    
    if user_cart and guest_cart and guest_cart.get("items"):
        # Promote the active guest cart into the authenticated cart. When the
        # saved user cart is empty we still need to keep the guest session's
        # items, otherwise repeat guest checkouts by the same email lose the
        # basket during pre-order customer binding.
        merged_items = list(user_cart.get("items", []))
        for g_item in guest_cart["items"]:
            existing_item = next((item for item in merged_items if item.get("cartItemId") == g_item.get("cartItemId")), None)
            if existing_item:
                existing_item["quantity"] += g_item.get("quantity", 0)
            else:
                merged_items.append(g_item)
        merged_items = await _canonicalize_merged_items(db_name, merged_items)
        await commerce_repository.update_cart(
            db_name,
            user_cart["id"],
            {"items": merged_items, **_cart_lifecycle(merged_items, status="recovered"), "recoveredAt": datetime.now(UTC)},
        )
        user_cart["items"] = merged_items
        final_cart = user_cart
    elif user_cart:
        # Only user cart exists (or guest is empty)
        final_cart = user_cart
    elif guest_cart:
        # User cart doesn't exist, but guest cart does - Convert guest items to user cart
        final_cart = await commerce_repository.create_cart(db_name, {
            "userId": user_id,
            "items": guest_cart.get("items", []),
            **_cart_lifecycle(guest_cart.get("items", []), status="recovered"),
            "recoveredAt": datetime.now(UTC),
            "createdAt": datetime.now(tz=UTC),
            "updatedAt": datetime.now(tz=UTC)
        })
    else:
        # Neither exists
        final_cart = {"items": []}
        
    # Final cleanup for User-mode: delete any guest cart by sessionId
    if guest_cart:
        await commerce_repository.delete_cart_by_session_id(db_name, session_id)
        clear_session_cookie = True
        
    return {
        "id": str(final_cart.get("id") or "") if final_cart else "",
        "items": final_cart.get("items", []) if final_cart else [],
        "revision": int(final_cart.get("revision") or 0) if final_cart else 0,
        "updatedAt": final_cart.get("updatedAt") if final_cart else None,
        "clear_session_cookie": clear_session_cookie,
    }

async def _write_cart_items(db_name: str, cart: dict[str, Any], items: list[dict[str, Any]], expected_revision: int | None) -> None:
    payload = {"items": items, **_cart_lifecycle(items)}
    if expected_revision is None:
        await commerce_repository.update_cart(db_name, cart["id"], payload)
        return
    updated = await commerce_repository.update_cart_if_revision(db_name, cart["id"], payload, expected_revision)
    if updated is None:
        raise ConflictError("Cart revision changed; refresh the cart before retrying")


async def add_item_to_cart(db_name: str, session_id: str, user_id: str | None, item_data: dict[str, Any], expected_revision: int | None = None) -> list[dict[str, Any]]:
    """
    Adds an item to the cart. If the item already exists (by cartItemId), increments quantity.
    item_data is expected to be the full product snapshot.
    """
    item_data = await canonical_cart_item(db_name, item_data)
    if user_id:
        cart = await commerce_repository.get_cart_by_user_id(db_name, user_id)
    else:
        cart = await commerce_repository.get_cart_by_session_id(db_name, session_id)
        
    cart_item_id = item_data.get("cartItemId")
    quantity_to_add = item_data.get("quantity", 1)
        
    if cart:
        items = list(cart.get("items", []))
        existing_item_index = next((i for i, item in enumerate(items) if item.get("cartItemId") == cart_item_id), -1)
        
        if existing_item_index > -1:
            items[existing_item_index] = await canonical_cart_item(
                db_name,
                {**items[existing_item_index], "quantity": items[existing_item_index]["quantity"] + quantity_to_add},
            )
            await _write_cart_items(db_name, cart, items, expected_revision)
        else:
            items.append(item_data)
            await _write_cart_items(db_name, cart, items, expected_revision)
        
        _invalidate_cart_cache(db_name, session_id, user_id)
        return items
    else:
        if expected_revision not in {None, 0}:
            raise ConflictError("Cart revision changed; refresh the cart before retrying")
        new_cart_obj = {
            "items": [item_data],
            **_cart_lifecycle([item_data]),
            "createdAt": datetime.now(tz=UTC),
            "updatedAt": datetime.now(tz=UTC)
        }
        if user_id:
            new_cart_obj["userId"] = user_id
        else:
            new_cart_obj["sessionId"] = session_id
            
        new_cart = await commerce_repository.create_cart(db_name, new_cart_obj)
        _invalidate_cart_cache(db_name, session_id, user_id)
        return new_cart.get("items", [])

async def update_item_quantity(db_name: str, session_id: str, user_id: str | None, cartItemId: str, quantity: int, expected_revision: int | None = None) -> list[dict[str, Any]]:
    """
    Updates the quantity of a specific item in the cart. If quantity is 0, removes the item.
    """
    if user_id:
        cart = await commerce_repository.get_cart_by_user_id(db_name, user_id)
    else:
        cart = await commerce_repository.get_cart_by_session_id(db_name, session_id)
        
    if not cart:
        return []
        
    items = list(cart.get("items", []))
    item_index = next((i for i, item in enumerate(items) if item.get("cartItemId") == cartItemId), -1)
    
    if item_index > -1:
        if quantity <= 0:
            items.pop(item_index)
        else:
            items[item_index] = await canonical_cart_item(
                db_name, {**items[item_index], "quantity": quantity}
            )
            
        await _write_cart_items(db_name, cart, items, expected_revision)
        _invalidate_cart_cache(db_name, session_id, user_id)
        return items
    
    return items

async def remove_from_cart(db_name: str, session_id: str, user_id: str | None, cartItemId: str | None = None, clear: bool = False, expected_revision: int | None = None) -> list[dict[str, Any]]:
    """
    Removes a specific item from the cart or clears the entire cart.
    """
    if user_id:
        cart = await commerce_repository.get_cart_by_user_id(db_name, user_id)
    else:
        cart = await commerce_repository.get_cart_by_session_id(db_name, session_id)
        
    if not cart:
        return []
        
    if clear:
        payload = {"items": [], **_cart_lifecycle([]), "clearedAt": datetime.now(UTC)}
        if expected_revision is None:
            await commerce_repository.update_cart(db_name, cart["id"], payload)
        elif await commerce_repository.update_cart_if_revision(db_name, cart["id"], payload, expected_revision) is None:
            raise ConflictError("Cart revision changed; refresh the cart before retrying")
        _invalidate_cart_cache(db_name, session_id, user_id)
        return []
        
    if not cartItemId:
        return cart.get("items", [])
        
    items = [item for item in cart.get("items", []) if item.get("cartItemId") != cartItemId]
    await _write_cart_items(db_name, cart, items, expected_revision)
    _invalidate_cart_cache(db_name, session_id, user_id)
    return items


async def capture_cart_contact(
    db_name: str,
    session_id: str,
    user_id: str | None,
    contact: dict[str, Any],
) -> dict[str, Any]:
    await get_or_create_cart(db_name, session_id, user_id)
    cart = (
        await commerce_repository.get_cart_by_user_id(db_name, user_id)
        if user_id
        else await commerce_repository.get_cart_by_session_id(db_name, session_id)
    )
    if not cart or not cart.get("items"):
        raise ValidationError("A cart with at least one item is required")
    normalized = {
        "email": str(contact["email"]).strip().lower(),
        "phone": str(contact.get("phone") or "").strip() or None,
        "marketingConsent": bool(contact.get("marketingConsent", False)),
        "checkoutStartedAt": cart.get("checkoutStartedAt") or datetime.now(UTC),
        **_cart_lifecycle(cart.get("items", [])),
    }
    updated = await commerce_repository.update_cart(db_name, cart["id"], normalized)
    _invalidate_cart_cache(db_name, session_id, user_id)
    return {
        "captured": True,
        "cartId": updated["id"] if updated else cart["id"],
        "email": normalized["email"],
    }


def create_cart_recovery_token(db_name: str, cart_id: str) -> str:
    settings = get_settings()
    expires_at = datetime.now(UTC) + timedelta(days=CART_RECOVERY_TTL_DAYS)
    return jwt.encode(
        {
            "type": CART_RECOVERY_TOKEN_TYPE,
            "db": db_name,
            "cartId": cart_id,
            "exp": int(expires_at.timestamp()),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )


def _decode_cart_recovery_token(db_name: str, token: str) -> str:
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
    except JWTError as exc:
        raise ValidationError("Cart recovery link is invalid or expired") from exc
    if payload.get("type") != CART_RECOVERY_TOKEN_TYPE or payload.get("db") != db_name:
        raise ValidationError("Cart recovery link does not belong to this store")
    cart_id = str(payload.get("cartId") or "")
    if not cart_id:
        raise ValidationError("Cart recovery link is invalid")
    return cart_id


async def list_abandoned_carts(
    db_name: str,
    *,
    inactivity_minutes: int,
    page: int,
    per_page: int,
) -> tuple[list[dict[str, Any]], int]:
    from app.services.abandoned_cart_recovery import enrich_abandoned_carts_with_recipients

    carts, total = await commerce_repository.mark_and_list_abandoned_carts(
        db_name,
        inactivity_minutes=inactivity_minutes,
        page=page,
        per_page=per_page,
    )
    for cart in carts:
        cart["recoveryToken"] = create_cart_recovery_token(db_name, cart["id"])
    await enrich_abandoned_carts_with_recipients(db_name, carts)
    return carts, total


async def recover_cart(
    db_name: str,
    *,
    token: str,
    session_id: str,
    user_id: str | None,
) -> list[dict[str, Any]]:
    source = await commerce_repository.get_cart_by_id(
        db_name, _decode_cart_recovery_token(db_name, token)
    )
    if not source or not source.get("items"):
        raise NotFoundError("The recoverable cart was not found")

    target = (
        await commerce_repository.get_cart_by_user_id(db_name, user_id)
        if user_id
        else await commerce_repository.get_cart_by_session_id(db_name, session_id)
    )
    if target and target["id"] != source["id"]:
        merged = list(target.get("items", []))
        for source_item in source.get("items", []):
            existing = next(
                (item for item in merged if item.get("cartItemId") == source_item.get("cartItemId")),
                None,
            )
            if existing:
                existing["quantity"] = int(existing.get("quantity") or 0) + int(source_item.get("quantity") or 0)
            else:
                merged.append(source_item)
        merged = await _canonicalize_merged_items(db_name, merged)
        await commerce_repository.update_cart(
            db_name,
            target["id"],
            {"items": merged, **_cart_lifecycle(merged, status="recovered"), "recoveredAt": datetime.now(UTC)},
        )
        await commerce_repository.update_cart(
            db_name,
            source["id"],
            {"items": [], "status": "merged", "mergedAt": datetime.now(UTC), "activeKey": None},
        )
        items = merged
    else:
        items = await _canonicalize_merged_items(db_name, list(source.get("items", [])))
        identity = {"userId": user_id, "sessionId": None, "activeKey": f"user:{user_id}"} if user_id else {
            "sessionId": session_id,
            "activeKey": f"session:{session_id}",
        }
        await commerce_repository.update_cart(
            db_name,
            source["id"],
            {**identity, "items": items, **_cart_lifecycle(items, status="recovered"), "recoveredAt": datetime.now(UTC)},
        )
    _invalidate_cart_cache(db_name, session_id, user_id)
    return items


async def complete_cart(
    db_name: str,
    session_id: str,
    user_id: str | None,
    *,
    order_id: str,
) -> None:
    cart = (
        await commerce_repository.get_cart_by_user_id(db_name, user_id)
        if user_id
        else await commerce_repository.get_cart_by_session_id(db_name, session_id)
    )
    if not cart:
        return
    await commerce_repository.update_cart(
        db_name,
        cart["id"],
        {
            "items": [],
            **_cart_lifecycle([], status="converted"),
            "convertedAt": datetime.now(UTC),
            "convertedOrderId": order_id,
            "activeKey": None,
        },
    )
    _invalidate_cart_cache(db_name, session_id, user_id)
