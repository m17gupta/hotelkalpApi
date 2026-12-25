from datetime import UTC, datetime
from typing import Any

from bson import ObjectId
from sqlalchemy.orm import Session

from app.models.commerce.shipments import CommerceShipment
from app.repositories.base import MongoRepository
from app.repositories.commerce.fulfillments import sync_order_fulfillment_state
from app.services.errors import ConflictError, NotFoundError


def _identifier(value: str) -> Any:
    try:
        return ObjectId(value)
    except Exception:
        return value


async def list_shipments(
    db: Session, *, tenant_slug: str, db_name: str, fulfillment_id: str | None = None
) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceShipment)
    filters: dict[str, Any] = {}
    if fulfillment_id:
        filters["fulfillment_id"] = fulfillment_id
    items = await repo.list(filters)
    return [item.model_dump(by_alias=True) for item in items]


async def create_shipment(
    db: Session, *, tenant_slug: str, db_name: str, **data: Any
) -> dict[str, Any]:
    from app.core.config import get_settings
    from app.db.mongo import get_runtime_motor_database

    database = get_runtime_motor_database(get_settings(), database_name=db_name)
    fulfillment_id = str(data["fulfillment_id"])
    fulfillment = await database["commerce_fulfillments"].find_one({
        "_id": _identifier(fulfillment_id)
    })
    if not fulfillment:
        raise NotFoundError(f"Fulfilment '{fulfillment_id}' not found")
    if fulfillment.get("status") not in ("pending_pick", "packed"):
        raise ConflictError("A shipment can only be created for a pending or packed fulfilment")
    await database["commerce_shipments"].create_index(
        [("tracking_number", 1)], unique=True, name="commerce_tracking_number_unique"
    )
    duplicate = await database["commerce_shipments"].find_one({
        "tracking_number": data["tracking_number"],
    })
    if duplicate:
        raise ConflictError("Tracking number has already been used in this business")

    now = datetime.now(UTC)
    shipment_object_id = ObjectId()
    shipment_id = str(shipment_object_id)
    claimed = await database["commerce_fulfillments"].update_one(
        {
            "_id": _identifier(fulfillment_id),
            "status": {"$in": ["pending_pick", "packed"]},
            "active_shipment_id": None,
        },
        {"$set": {
            "active_shipment_id": shipment_id,
            "status": "shipped",
            "shipped_at": now.isoformat(),
            "updatedAt": now,
        }},
    )
    if claimed.matched_count != 1:
        raise ConflictError("Fulfilment already has an active shipment")
    document = {
        "_id": shipment_object_id,
        "fulfillment_id": fulfillment_id,
        "carrier": data["carrier"],
        "service_level": data.get("service_level"),
        "tracking_number": data["tracking_number"],
        "metadata_json": data.get("metadata") or {},
        "status": "shipped",
        "shipped_at": now.isoformat(),
        "createdAt": now,
        "updatedAt": now,
    }
    try:
        await database["commerce_shipments"].insert_one(document)
    except Exception:
        await database["commerce_fulfillments"].update_one(
            {
                "_id": _identifier(fulfillment_id),
                "active_shipment_id": shipment_id,
            },
            {
                "$set": {"status": "packed", "updatedAt": datetime.now(UTC)},
                "$unset": {"active_shipment_id": ""},
            },
        )
        raise
    order_id = str(fulfillment["order_id"])
    invoice = await database["commerce_invoices"].find_one({"order_id": order_id})
    if not invoice:
        try:
            from app.repositories.commerce.orders import issue_order_invoice
            await issue_order_invoice(
                db,
                tenant_slug=tenant_slug,
                db_name=db_name,
                actor_user_id="shipment-dispatch",
                order_id=order_id,
            )
        except Exception:
            pass
    await sync_order_fulfillment_state(
        db_name=db_name, order_id=order_id
    )
    try:
        from app.services.commerce_order_emails import trigger_order_email
        trigger_order_email(
            db_name,
            order_id,
            "order_shipped",
            extra_context={
                "tracking_number": data.get("tracking_number"),
                "carrier": data.get("carrier"),
            },
        )
    except Exception:
        pass
    return {
        **{key: value for key, value in document.items() if key != "_id"},
        "id": shipment_id,
    }


async def update_shipment_status(
    db: Session, *, tenant_slug: str, db_name: str, **data: Any
) -> dict[str, Any]:
    from app.core.config import get_settings
    from app.db.mongo import get_runtime_motor_database

    database = get_runtime_motor_database(get_settings(), database_name=db_name)
    shipment_id = str(data["shipment_id"])
    target_raw = data.get("status")
    target = str(target_raw).strip() if target_raw is not None else None

    shipment = await database["commerce_shipments"].find_one({
        "_id": _identifier(shipment_id)
    })
    if not shipment:
        raise NotFoundError(f"Shipment '{shipment_id}' not found")
    current = str(shipment.get("status") or "shipped")

    now = datetime.now(UTC)

    def _parse_event_ts(ts_val: Any) -> datetime | None:
        if not ts_val:
            return None
        if isinstance(ts_val, datetime):
            return ts_val if ts_val.tzinfo else ts_val.replace(tzinfo=UTC)
        try:
            s = str(ts_val).replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except Exception:
            return None

    incoming_ts = _parse_event_ts(data.get("timestamp") or data.get("occurred_at"))
    event_entry = {
        "status": target or current,
        "description": str(data.get("description") or data.get("reason") or f"Status event: {target or current}"),
        "location": data.get("location"),
        "timestamp": data.get("timestamp") or (incoming_ts.isoformat() if incoming_ts else now.isoformat()),
    }

    # 1. Unknown or UN status: do NOT change status. Record event and log warning.
    if target is None or target.lower() in {"none", "unknown", "un"}:
        logger.warning(
            "Shipment %s received event with unknown/unmapped status; recording event without changing status from %s",
            shipment_id, current
        )
        await database["commerce_shipments"].update_one(
            {"_id": _identifier(shipment_id)},
            {"$push": {"tracking_events": event_entry}, "$set": {"updatedAt": now}},
        )
        return {"success": True, "id": shipment_id, "status": current}

    # 2. Terminal statuses cannot transition to anything
    if current in {"delivered", "returned_to_sender", "voided", "cancelled"}:
        await database["commerce_shipments"].update_one(
            {"_id": _identifier(shipment_id)},
            {"$push": {"tracking_events": event_entry}, "$set": {"updatedAt": now}},
        )
        return {"success": True, "id": shipment_id, "status": current}

    # 3. Same status
    if target == current:
        await database["commerce_shipments"].update_one(
            {"_id": _identifier(shipment_id)},
            {"$push": {"tracking_events": event_entry}, "$set": {"updatedAt": now}},
        )
        return {"success": True, "id": shipment_id, "status": current}

    # 4. Out-of-order protection: compare event timestamps (occurred_at / timestamp)
    if incoming_ts:
        existing_events = shipment.get("tracking_events") or []
        existing_ts = [_parse_event_ts(e.get("timestamp") or e.get("occurred_at")) for e in existing_events]
        valid_ts = [t for t in existing_ts if t is not None]
        if valid_ts and incoming_ts < max(valid_ts):
            logger.warning(
                "Shipment %s received older event timestamp (%s < latest %s). Recording event without changing status from %s",
                shipment_id, incoming_ts.isoformat(), max(valid_ts).isoformat(), current
            )
            await database["commerce_shipments"].update_one(
                {"_id": _identifier(shipment_id)},
                {"$push": {"tracking_events": event_entry}, "$set": {"updatedAt": now}},
            )
            return {"success": True, "id": shipment_id, "status": current}

    transitions: dict[str, set[str]] = {
        "label_created": {
            "in_transit", "out_for_delivery", "delivery_attempted",
            "exception", "delivered", "returned_to_sender", "voided", "cancelled", "shipped",
        },
        "shipped": {
            "in_transit", "out_for_delivery", "delivery_attempted",
            "exception", "delivered", "returned_to_sender", "voided", "cancelled",
        },
        "in_transit": {
            "out_for_delivery", "delivery_attempted", "exception", "delivered",
            "returned_to_sender", "cancelled",
        },
        "out_for_delivery": {
            "in_transit", "delivery_attempted", "exception", "delivered",
            "returned_to_sender", "cancelled",
        },
        "delivery_attempted": {
            "in_transit", "out_for_delivery", "delivered", "exception",
            "returned_to_sender", "cancelled",
        },
        "exception": {
            "in_transit", "out_for_delivery", "delivery_attempted", "delivered",
            "returned_to_sender", "cancelled",
        },
        "delivered": set(),
        "returned_to_sender": set(),
        "voided": set(),
        "cancelled": set(),
    }

    ranks = {
        "label_created": 1,
        "shipped": 1,
        "in_transit": 2,
        "out_for_delivery": 3,
        "delivery_attempted": 3,
        "exception": 3,
        "delivered": 4,
        "returned_to_sender": 4,
        "voided": 4,
        "cancelled": 4,
    }

    if target in {"voided", "cancelled"} and current not in {"label_created", "shipped"}:
        raise ConflictError(f"Shipment cannot transition from '{current}' to '{target}'; package already in transit")

    if target not in transitions.get(current, set()):
        raise ConflictError(f"Shipment cannot transition from '{current}' to '{target}'")

    reason = str(data.get("reason") or data.get("description") or "").strip()
    if target == "delivered" and not reason:
        reason = "Delivered to recipient"

    update: dict[str, Any] = {"status": target, "updatedAt": now}
    if target == "delivered":
        update["delivered_at"] = now.isoformat()
        update["delivery_reason"] = reason
    elif target in {"voided", "cancelled"}:
        update["voided_at"] = now.isoformat()

    transitioned = await database["commerce_shipments"].update_one(
        {"_id": _identifier(shipment_id), "status": current},
        {"$set": update, "$push": {"tracking_events": event_entry}},
    )
    if transitioned.matched_count != 1:
        raise ConflictError("Shipment state changed concurrently; refresh and retry")

    fulfillment_id = shipment.get("fulfillment_id")
    fulfillment = None
    if fulfillment_id:
        fulfillment = await database["commerce_fulfillments"].find_one({
            "_id": _identifier(str(fulfillment_id))
        })
        if fulfillment:
            if target == "delivered":
                await database["commerce_fulfillments"].update_one(
                    {
                        "_id": _identifier(str(fulfillment_id)),
                        "active_shipment_id": shipment_id,
                    },
                    {"$set": {
                        "status": "delivered",
                        "delivered_at": now.isoformat(),
                        "updatedAt": now,
                    }},
                )
            elif target in {"cancelled", "voided"}:
                await database["commerce_fulfillments"].update_one(
                    {
                        "_id": _identifier(str(fulfillment_id)),
                        "active_shipment_id": shipment_id,
                    },
                    {
                        "$set": {"status": "packed", "updatedAt": now},
                        "$unset": {"active_shipment_id": ""},
                    },
                )

            if fulfillment.get("order_id"):
                await sync_order_fulfillment_state(
                    db_name=db_name, order_id=str(fulfillment["order_id"])
                )
    elif shipment.get("order_id"):
        await sync_order_fulfillment_state(
            db_name=db_name, order_id=str(shipment["order_id"])
        )

    resolved_order_id = str((fulfillment.get("order_id") if fulfillment else None) or shipment.get("order_id") or "")
    if resolved_order_id:
        if target == "delivered":
            try:
                from app.services.commerce_order_emails import trigger_order_email
                trigger_order_email(
                    db_name,
                    resolved_order_id,
                    "order_delivered",
                    extra_context={
                        "tracking_number": shipment.get("tracking_number"),
                        "carrier": shipment.get("carrier"),
                    },
                )
            except Exception:
                pass
        elif target in {"shipped", "in_transit"}:
            try:
                from app.services.commerce_order_emails import trigger_order_email
                trigger_order_email(
                    db_name,
                    resolved_order_id,
                    "order_shipped",
                    extra_context={
                        "tracking_number": shipment.get("tracking_number"),
                        "carrier": shipment.get("carrier"),
                    },
                )
            except Exception:
                pass

    return {"success": True, "id": shipment_id, "status": target}
