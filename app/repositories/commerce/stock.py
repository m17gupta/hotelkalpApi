from typing import Any
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.warehouses import CommerceWarehouseStock
from app.models.commerce.stock import CommerceStockLedgerEntry


async def list_stock_levels(
    db: Session, *, tenant_slug: str, db_name: str,
    warehouse_id: str | None = None, variant_id: str | None = None
) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceWarehouseStock)
    filters: dict[str, Any] = {}
    if warehouse_id:
        filters["warehouse_id"] = warehouse_id
    if variant_id:
        filters["variant_id"] = variant_id
    items = await repo.list(filters)
    return [item.model_dump(by_alias=True) for item in items]


async def list_stock_ledger(
    db: Session, *, tenant_slug: str, db_name: str,
    warehouse_id: str | None = None, variant_id: str | None = None
) -> list[dict[str, Any]]:
    repo = MongoRepository(db_name, CommerceStockLedgerEntry)
    filters: dict[str, Any] = {}
    if warehouse_id:
        filters["warehouse_id"] = warehouse_id
    if variant_id:
        filters["variant_id"] = variant_id
    items = await repo.list(filters)
    return [item.model_dump(by_alias=True) for item in items]


async def adjust_stock(
    db: Session, *, tenant_slug: str, db_name: str, actor_user_id: str,
    warehouse_id: str, variant_id: str, quantity_delta: int,
    notes: str | None = None, low_stock_threshold: int | None = None
) -> dict[str, Any]:
    stock_repo = MongoRepository(db_name, CommerceWarehouseStock)
    ledger_repo = MongoRepository(db_name, CommerceStockLedgerEntry)

    existing = await stock_repo.find_one({
        "warehouse_id": warehouse_id,
        "variant_id": variant_id
    })

    if existing:
        current_on_hand = getattr(existing, "on_hand_quantity", 0)
        new_on_hand = current_on_hand + quantity_delta
        if new_on_hand < 0:
            raise ValueError("Insufficient stock")
        update_data = {"on_hand_quantity": new_on_hand}
        if low_stock_threshold is not None:
            update_data["low_stock_threshold"] = low_stock_threshold
        await stock_repo.update(str(existing.id), update_data)
        balance_after = new_on_hand
    else:
        if quantity_delta < 0:
            raise ValueError("Insufficient stock")
        await stock_repo.create({
            "warehouse_id": warehouse_id,
            "variant_id": variant_id,
            "on_hand_quantity": quantity_delta,
            "reserved_quantity": 0,
            "low_stock_threshold": low_stock_threshold or 0,
        })
        balance_after = quantity_delta

    await ledger_repo.create({
        "warehouse_id": warehouse_id,
        "variant_id": variant_id,
        "entry_type": "adjustment",
        "quantity_delta": quantity_delta,
        "balance_after": balance_after,
        "notes": notes or "",
        "recorded_by_user_id": actor_user_id,
    })

    return {
        "warehouse_id": warehouse_id,
        "variant_id": variant_id,
        "quantity_delta": quantity_delta,
        "balance_after": balance_after,
    }


async def create_warehouse_stock(
    db: Session, *, tenant_slug: str, db_name: str, **data: Any
) -> dict[str, Any]:
    item = await MongoRepository(db_name, CommerceWarehouseStock).create(data)
    return item.model_dump(by_alias=True)


async def create_stock_ledger_entry(
    db: Session, *, tenant_slug: str, db_name: str, **data: Any
) -> dict[str, Any]:
    item = await MongoRepository(db_name, CommerceStockLedgerEntry).create(data)
    return item.model_dump(by_alias=True)
