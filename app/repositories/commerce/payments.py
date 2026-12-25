from typing import Any
from datetime import datetime
from sqlalchemy.orm import Session

from app.repositories.commerce.orders import _json_safe


async def list_payments(
    db: Session, *, tenant_slug: str, db_name: str, order_id: str | None = None
) -> list[dict[str, Any]]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    filters: dict[str, Any] = {}
    if order_id:
        filters["order_id"] = order_id
    cursor = mongo_db["commerce_payments"].find(filters).sort("createdAt", -1)
    items = await cursor.to_list(length=100)
    return [_json_safe({**item, "id": str(item["_id"])}) for item in items]


async def record_payment(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
    now = datetime.now()
    doc = {
        **data,
        "received_at": now.isoformat(),
        "createdAt": now,
        "updatedAt": now,
    }
    result = await mongo_db["commerce_payments"].insert_one(doc)
    doc["id"] = str(result.inserted_id)

    # Update order paid amount and payment status through state machine
    order_id = data.get("order_id")
    if order_id:
        from app.services.commerce_order_state import set_payment_status, get_order_by_id
        amount = int(data.get("amount_minor", 0))
        order = await get_order_by_id(db_name, str(order_id))
        new_paid = int(order.get("paid_minor", 0)) + amount
        total = int(order.get("total_minor", 0))
        new_balance = max(0, total - new_paid)
        target_payment_status = "paid" if new_balance == 0 else "authorized"
        await set_payment_status(
            db_name=db_name,
            order_id=str(order_id),
            to_status=target_payment_status,
            actor={"type": "operator", "id": str(data.get("actor_user_id") or "admin")},
            reason="Payment recorded",
            payment_fields={"paid_minor": new_paid, "balance_minor": new_balance, "paidAt": now.isoformat()},
        )
    return _json_safe(doc)
