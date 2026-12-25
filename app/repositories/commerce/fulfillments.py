from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from bson import ObjectId
from sqlalchemy.orm import Session

from app.models.commerce.fulfillments import CommerceFulfillment
from app.repositories.base import MongoRepository
from app.services.errors import ConflictError, NotFoundError


def _identifier(value: str) -> Any:
    try:
        return ObjectId(value)
    except Exception:
        return value


async def sync_order_fulfillment_state(*, db_name: str, order_id: str) -> None:
    """Derive the order projection from delivered fulfilment-line evidence via state machine."""
    from app.services.commerce_order_state import recompute_fulfillment_status
    await recompute_fulfillment_status(
        db_name=db_name,
        order_id=order_id,
        actor={"type": "system", "id": "fulfillment-sync"},
    )


async def list_fulfillments(
    db: Session, *, tenant_slug: str, db_name: str, order_id: str | None = None
) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceFulfillment)
    filters: dict[str, Any] = {}
    if order_id:
        filters["order_id"] = order_id
    items = await repo.list(filters)
    return [item.model_dump(by_alias=True) for item in items]


async def create_fulfillment(
    db: Session, *, tenant_slug: str, db_name: str, **data: Any
) -> dict[str, Any]:
    from app.core.config import get_settings
    from app.db.mongo import get_runtime_motor_database

    database = get_runtime_motor_database(get_settings(), database_name=db_name)
    order_id = str(data["order_id"])
    order = await database["commerce_orders"].find_one({"_id": _identifier(order_id)})
    if not order:
        raise NotFoundError(f"Order '{order_id}' not found")
    if order.get("status") == "cancelled":
        raise ConflictError("A cancelled order cannot be fulfilled")

    order_lines = {
        str(item.get("orderLineId")): item
        for item in order.get("items") or []
        if item.get("orderLineId")
    }
    requested: dict[str, int] = defaultdict(int)
    for line in data.get("lines") or []:
        line_id = str(line["order_line_id"])
        if line_id not in order_lines:
            raise ConflictError(f"Fulfilment line '{line_id}' is not part of this order")
        requested[line_id] += int(line["quantity"])

    allocation_state = order.get("fulfillmentAllocatedQuantities")
    if not isinstance(allocation_state, dict):
        raise ConflictError(
            "Order lacks atomic fulfilment allocation counters; reconcile the order before fulfilment"
        )
    allocation_filter: dict[str, Any] = {
        "_id": _identifier(order_id),
        "status": {"$ne": "cancelled"},
    }
    allocation_increment: dict[str, int] = {}
    for line_id, quantity in requested.items():
        remaining_ceiling = int(order_lines[line_id]["quantity"]) - quantity
        allocation_filter[f"fulfillmentAllocatedQuantities.{line_id}"] = {
            "$lte": remaining_ceiling
        }
        allocation_increment[f"fulfillmentAllocatedQuantities.{line_id}"] = quantity
    claimed = await database["commerce_orders"].update_one(
        allocation_filter,
        {"$inc": allocation_increment, "$set": {"updatedAt": datetime.now(UTC)}},
    )
    if claimed.matched_count != 1:
        raise ConflictError("Fulfilment quantity exceeds the remaining order allocation")

    now = datetime.now(UTC)
    fulfillment_object_id = ObjectId()
    fulfillment_id = str(fulfillment_object_id)
    document = {
        "_id": fulfillment_object_id,
        "order_id": order_id,
        "warehouse_id": data.get("warehouse_id"),
        "fulfillment_number": f"FUL-{now.strftime('%Y%m%d%H%M%S%f')}",
        "status": "pending_pick",
        "created_by_user_id": str(data["actor_user_id"]),
        "createdAt": now,
        "updatedAt": now,
    }
    fulfillment_lines = [{
        "fulfillment_id": fulfillment_id,
        "order_line_id": line_id,
        "variant_id": str(order_lines[line_id].get("variantId") or ""),
        "quantity": quantity,
        "createdAt": now,
        "updatedAt": now,
    } for line_id, quantity in requested.items()]
    try:
        await database["commerce_fulfillments"].insert_one(document)
        inserted = await database["commerce_fulfillment_lines"].insert_many(fulfillment_lines)
        for line, inserted_id in zip(fulfillment_lines, inserted.inserted_ids, strict=True):
            line["id"] = str(inserted_id)
    except Exception:
        await database["commerce_fulfillment_lines"].delete_many({
            "fulfillment_id": fulfillment_id
        })
        await database["commerce_fulfillments"].delete_one({"_id": fulfillment_object_id})
        await database["commerce_orders"].update_one(
            {"_id": _identifier(order_id)},
            {"$inc": {field: -quantity for field, quantity in allocation_increment.items()}},
        )
        raise
    if order.get("status") == "confirmed":
        from app.services.commerce_order_state import transition_order_status
        await transition_order_status(
            db_name=db_name,
            order_id=order_id,
            to_status="processing",
            actor={"type": "system", "id": str(data.get("actor_user_id") or "fulfillment-system")},
            reason="First fulfillment created",
        )
    await sync_order_fulfillment_state(db_name=db_name, order_id=order_id)
    public_document = {key: value for key, value in document.items() if key != "_id"}
    public_lines = [
        {key: value for key, value in line.items() if key != "_id"}
        for line in fulfillment_lines
    ]
    return {**public_document, "id": fulfillment_id, "lines": public_lines}


async def update_fulfillment_status(
    db: Session, *, tenant_slug: str, db_name: str, **data: Any
) -> dict[str, Any]:
    from app.core.config import get_settings
    from app.db.mongo import get_runtime_motor_database

    database = get_runtime_motor_database(get_settings(), database_name=db_name)
    fulfillment_id = str(data["fulfillment_id"])
    target = str(data["status"])
    fulfillment = await database["commerce_fulfillments"].find_one({
        "_id": _identifier(fulfillment_id)
    })
    if not fulfillment:
        raise NotFoundError(f"Fulfilment '{fulfillment_id}' not found")
    transitions = {
        "pending_pick": {"packed", "cancelled"},
        # Shipment creation and delivery own the shipped/delivered transitions.
        "packed": {"cancelled"},
        "shipped": set(),
        "delivered": set(),
        "cancelled": set(),
    }
    current = str(fulfillment.get("status") or "pending_pick")
    if target == current:
        return {"success": True, "id": fulfillment_id, "status": target}
    if target not in transitions.get(current, set()):
        raise ConflictError(f"Fulfilment cannot transition from '{current}' to '{target}'")
    now = datetime.now(UTC)
    update: dict[str, Any] = {"status": target, "updatedAt": now}
    if target == "packed":
        update["packed_at"] = now.isoformat()
    elif target == "shipped":
        update["shipped_at"] = now.isoformat()
    elif target == "delivered":
        update["delivered_at"] = now.isoformat()
    transitioned = await database["commerce_fulfillments"].update_one(
        {"_id": _identifier(fulfillment_id), "status": current}, {"$set": update}
    )
    if transitioned.matched_count != 1:
        raise ConflictError("Fulfilment state changed concurrently; refresh and retry")
    if target == "cancelled":
        lines = await database["commerce_fulfillment_lines"].find({
            "fulfillment_id": fulfillment_id
        }).to_list(length=1000)
        release: dict[str, int] = defaultdict(int)
        for line in lines:
            release[f"fulfillmentAllocatedQuantities.{line['order_line_id']}"] -= int(
                line["quantity"]
            )
        if release:
            await database["commerce_orders"].update_one(
                {"_id": _identifier(str(fulfillment["order_id"]))},
                {"$inc": dict(release), "$set": {"updatedAt": now}},
            )
    await sync_order_fulfillment_state(
        db_name=db_name, order_id=str(fulfillment["order_id"])
    )
    return {"success": True, "id": fulfillment_id, "status": target}
