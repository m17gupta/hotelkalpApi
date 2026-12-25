from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from bson import ObjectId

from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database
from app.services.errors import ConflictError


RESERVATION_TTL_MINUTES = 30


def _db(db_name: str):
    return get_runtime_motor_database(get_settings(), database_name=db_name)


def _identifier(value: str) -> Any:
    try:
        return ObjectId(value)
    except Exception:
        return value


async def reserve_order_inventory(*, db_name: str, tenant_id: str, order_id: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Atomically decrement each variant and compensate prior lines on failure.

    The conditional `$gte` update prevents overselling under concurrent orders.
    A durable reservation record makes consume/release idempotent and auditable.
    """
    database = _db(db_name)
    quantities: dict[str, int] = defaultdict(int)
    for item in items:
        # Only canonical server quote/order snapshots reach this service. Older
        # snapshots without the field retain their original tracked behavior.
        if item.get('stockTracked') is False:
            continue
        variant_id = str(item.get("variantId") or "")
        if not variant_id and item.get("productId"):
            p_var = await database["commerce_variants"].find_one(
                {"productId": _identifier(str(item["productId"])), "status": "active"}
            )
            if p_var:
                variant_id = str(p_var["_id"])
        if not variant_id:
            raise ConflictError("Every transactional cart line requires a stock-bearing variant")
        quantities[variant_id] += int(item.get("quantity", 0))
    reservations = database["commerce_inventory_reservations"]
    active_existing = await reservations.find({
        "tenantId": tenant_id, "orderId": order_id, "status": "reserved"
    }).to_list(length=500)
    if active_existing:
        return [{**row, "id": str(row.get("_id"))} for row in active_existing]

    await reservations.delete_many({
        "tenantId": tenant_id, "orderId": order_id, "status": {"$in": ["released", "restocked", "releasing", "restocking"]}
    })

    reserved: list[tuple[str, int]] = []
    now = datetime.now(UTC)
    try:
        for variant_id, quantity in quantities.items():
            result = await database["commerce_variants"].update_one(
                {"_id": _identifier(variant_id), "status": "active", "stock": {"$gte": quantity}},
                {"$inc": {"stock": -quantity}, "$set": {"updatedAt": now}},
            )
            if result.matched_count != 1:
                raise ConflictError(f"Insufficient stock for variant '{variant_id}'")
            reserved.append((variant_id, quantity))

        documents = [{
            "tenantId": tenant_id,
            "orderId": order_id,
            "variantId": variant_id,
            "quantity": quantity,
            "status": "reserved",
            "createdAt": now,
            "expiresAt": now + timedelta(minutes=RESERVATION_TTL_MINUTES),
        } for variant_id, quantity in reserved]
        if documents:
            await reservations.insert_many(documents)
        return [{**row, "id": str(row.get("_id"))} for row in documents]
    except Exception:
        for variant_id, quantity in reserved:
            await database["commerce_variants"].update_one(
                {"_id": _identifier(variant_id)},
                {"$inc": {"stock": quantity}, "$set": {"updatedAt": datetime.now(UTC)}},
            )
        raise


async def consume_order_inventory(*, db_name: str, tenant_id: str, order_id: str) -> int:
    result = await _db(db_name)["commerce_inventory_reservations"].update_many(
        {"tenantId": tenant_id, "orderId": order_id, "status": "reserved"},
        {"$set": {"status": "consumed", "consumedAt": datetime.now(UTC)}},
    )
    return int(result.modified_count)


async def release_order_inventory(*, db_name: str, tenant_id: str, order_id: str, reason: str) -> int:
    database = _db(db_name)
    collection = database["commerce_inventory_reservations"]
    rows = await collection.find({"tenantId": tenant_id, "orderId": order_id, "status": "reserved"}).to_list(length=500)
    released = 0
    for row in rows:
        claim = await collection.update_one(
            {"_id": row["_id"], "status": "reserved"},
            {"$set": {"status": "releasing", "releaseReason": reason, "updatedAt": datetime.now(UTC)}},
        )
        if claim.matched_count != 1:
            continue
        await database["commerce_variants"].update_one(
            {"_id": _identifier(str(row["variantId"]))},
            {"$inc": {"stock": int(row["quantity"])}, "$set": {"updatedAt": datetime.now(UTC)}},
        )
        await collection.update_one(
            {"_id": row["_id"], "status": "releasing"},
            {"$set": {"status": "released", "releasedAt": datetime.now(UTC)}},
        )
        released += 1
    return released


async def restock_consumed_order_inventory(
    *, db_name: str, tenant_id: str, order_id: str, reason: str
) -> int:
    """Return consumed stock for an unfulfilled cancelled order exactly once."""
    database = _db(db_name)
    collection = database["commerce_inventory_reservations"]
    rows = await collection.find(
        {"tenantId": tenant_id, "orderId": order_id, "status": "consumed"}
    ).to_list(length=500)
    restored = 0
    for row in rows:
        now = datetime.now(UTC)
        claim = await collection.update_one(
            {"_id": row["_id"], "status": "consumed"},
            {
                "$set": {
                    "status": "restocking",
                    "restockReason": reason,
                    "updatedAt": now,
                }
            },
        )
        if claim.matched_count != 1:
            continue
        await database["commerce_variants"].update_one(
            {"_id": _identifier(str(row["variantId"]))},
            {"$inc": {"stock": int(row["quantity"])}, "$set": {"updatedAt": now}},
        )
        await collection.update_one(
            {"_id": row["_id"], "status": "restocking"},
            {"$set": {"status": "restocked", "restockedAt": datetime.now(UTC)}},
        )
        restored += 1
    return restored
