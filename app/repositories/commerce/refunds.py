from typing import Any
from datetime import datetime
from sqlalchemy.orm import Session


async def list_refunds(
    db: Session, *, tenant_slug: str, db_name: str, order_id: str | None = None
) -> list[dict[str, Any]]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    filters: dict[str, Any] = {}
    if order_id:
        filters["order_id"] = order_id
    cursor = mongo_db["commerce_refunds"].find(filters).sort("createdAt", -1)
    items = await cursor.to_list(length=100)
    for item in items:
        item["id"] = str(item["_id"])
    return items


async def record_refund(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    now = datetime.now()
    doc = {
        **data,
        "refunded_at": now.isoformat(),
        "status": "processed",
        "createdAt": now,
        "updatedAt": now,
    }
    result = await mongo_db["commerce_refunds"].insert_one(doc)
    doc["id"] = str(result.inserted_id)

    # Update order refunded amount and payment status through state machine
    order_id = data.get("order_id")
    if order_id:
        from app.services.commerce_order_state import set_payment_status, get_order_by_id
        amount = int(data.get("amount_minor", 0))
        order = await get_order_by_id(db_name, str(order_id))
        new_refunded = int(order.get("refunded_minor", 0)) + amount
        paid = int(order.get("paid_minor", order.get("total_minor", 0)))
        target_payment_status = "refunded" if new_refunded >= paid else "partially_refunded"
        await set_payment_status(
            db_name=db_name,
            order_id=str(order_id),
            to_status=target_payment_status,
            actor={"type": "operator", "id": str(data.get("actor_user_id") or "admin")},
            reason="Refund recorded",
            payment_fields={"refunded_minor": new_refunded, "balance_minor": max(0, paid - new_refunded)},
        )
        try:
            from app.services.commerce_order_emails import trigger_order_email
            trigger_order_email(
                db_name,
                str(order_id),
                "order_refunded",
                extra_context={"amount_minor": amount, "reason": data.get("reason")},
            )
        except Exception:
            pass
    return doc
