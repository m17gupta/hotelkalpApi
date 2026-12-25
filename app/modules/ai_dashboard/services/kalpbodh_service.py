from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any
from uuid import uuid4

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo import ASCENDING, DESCENDING

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.core.database import db
from app.modules.ai_dashboard.core.role_contract import ROLE_PROFILE_META, can_write_role, normalize_app_role, normalize_role_profile
from app.modules.ai_dashboard.services.commerce_service import get_commerce_service
from app.modules.ai_dashboard.services.helpers.kalpbodh_parser_utils import (
    category_preview as kb_category_preview,
    extract_category_reference as kb_extract_category_reference,
    extract_limit as kb_extract_limit,
    extract_order_reference as kb_extract_order_reference,
    extract_product_reference as kb_extract_product_reference,
    extract_status as kb_extract_status,
    field_value as kb_field_value,
    is_cancel_message as kb_is_cancel_message,
    is_confirm_message as kb_is_confirm_message,
    order_preview as kb_order_preview,
    parse_category_name as kb_parse_category_name,
    parse_order_customer_name as kb_parse_order_customer_name,
    parse_product_name as kb_parse_product_name,
    product_preview as kb_product_preview,
    suggestion_chips as kb_suggestion_chips,
    terminal_command_response as kb_terminal_command_response,
)
from app.modules.ai_dashboard.services.helpers.kalpbodh_utils import (
    _add_days,
    _as_utc,
    _extract_decimal,
    _extract_email,
    _iso,
    _session_title_from_text,
    _slug_token,
    _utc_now,
)

class KalpBodhService:
    def __init__(self):
        self._client = db.get_client()
        self._master_db_name = settings.MONGODB_DB
        self._indexed_dbs: set[str] = set()

    def _tenant_db_name(self, tenant_id: str | None, auth_context: dict[str, Any]) -> str:
        role = normalize_app_role(auth_context.get("role"), auth_context.get("tenant_id"))
        token_tenant = str(auth_context.get("tenant_id") or "").strip() or None
        requested_tenant = str(tenant_id or "").strip() or None

        if role == "super_admin":
            return requested_tenant or str(auth_context.get("db_name") or "").strip() or self._master_db_name

        if requested_tenant and requested_tenant != token_tenant:
            raise PermissionError("Cannot access KalpBodh data for another tenant")
        if not token_tenant:
            raise PermissionError("Missing tenant context in token")
        return token_tenant

    def _collections_for(self, tenant_db_name: str) -> tuple[AsyncIOMotorCollection, AsyncIOMotorCollection]:
        tenant_db = self._client[tenant_db_name]
        return tenant_db["ai_interactions"], tenant_db["ai_messages"]

    @staticmethod
    def _active_role_view(auth_context: dict[str, Any]) -> str:
        return normalize_role_profile(
            auth_context.get("role_view") or auth_context.get("role_profile") or auth_context.get("role"),
            auth_context.get("tenant_id"),
        )

    @staticmethod
    def _session_query(
        *,
        session_id: str | None = None,
        tenant_db_name: str,
        role_view: str,
    ) -> dict[str, Any]:
        query: dict[str, Any] = {
            "$and": [
                {"$or": [{"tenant_key": tenant_db_name}, {"tenant_key": {"$exists": False}}]},
                {
                    "$or": [
                        {"role_view": role_view},
                        {"role_view": {"$exists": False}},
                        {"role_profile": role_view},
                    ]
                },
            ]
        }
        if session_id:
            query["session_id"] = session_id
        return query

    async def ensure_indexes(self) -> None:
        await self._ensure_indexes_for_db(self._master_db_name)

    async def _ensure_indexes_for_db(self, tenant_db_name: str) -> None:
        if tenant_db_name in self._indexed_dbs:
            return
        interactions, messages = self._collections_for(tenant_db_name)
        await interactions.create_index([("session_id", ASCENDING)], unique=True)
        await interactions.create_index([("updated_at", DESCENDING)])
        await interactions.create_index([("tenant_key", ASCENDING), ("role_view", ASCENDING), ("updated_at", DESCENDING)])
        await interactions.create_index([("created_by", ASCENDING), ("updated_at", DESCENDING)])
        await interactions.create_index([("role_profile", ASCENDING), ("updated_at", DESCENDING)])
        await interactions.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)
        await messages.create_index([("session_id", ASCENDING), ("created_at", ASCENDING)])
        await messages.create_index([("tenant_key", ASCENDING), ("role_view", ASCENDING), ("created_at", DESCENDING)])
        await messages.create_index([("role", ASCENDING), ("created_at", DESCENDING)])
        await messages.create_index([("username", ASCENDING), ("created_at", DESCENDING)])
        await messages.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)
        self._indexed_dbs.add(tenant_db_name)

    async def bootstrap(
        self,
        *,
        tenant_id: str | None,
        route_context: str | None,
        auth_context: dict[str, Any],
    ) -> dict[str, Any]:
        tenant_db_name = self._tenant_db_name(tenant_id, auth_context)
        await self._ensure_indexes_for_db(tenant_db_name)
        role_profile = normalize_role_profile(auth_context.get("role_profile"), auth_context.get("tenant_id"))
        role_view = self._active_role_view(auth_context)
        route = str(route_context or "").strip() or "/kalpbodh"
        chips = self._suggestion_chips(route)
        role_meta = ROLE_PROFILE_META.get(role_view, {})
        suggestion_objects = [
            {
                "key": f"chip_{idx + 1}",
                "label": chip,
                "prompt": chip,
                "roleScopes": [role_view],
                "moduleScopes": [],
                "priority": idx + 1,
            }
            for idx, chip in enumerate(chips)
        ]
        enabled_modules = ["orchestrator", "ai_training", "dashboard", "website", "kalpbodh", "terminal"]
        terminology_pack = {
            "key": "global_english_pack",
            "name": "Global English Pack",
            "labels": {
                "kalp_bodh": "KalpBodh",
                "kalp_bodhi": "KalpBodhi",
                "session_history": "Session History",
                "action_plan": "Action Plan",
            },
        }
        retention_policy = {
            "key": "kalpbodh_default_ttl",
            "sessionTtlDays": 7,
            "artifactTtlDays": 7,
            "autoPurgeEnabled": True,
        }

        return {
            "tenant_id": tenant_db_name,
            "tenantKey": tenant_db_name,
            "role": normalize_app_role(auth_context.get("role"), auth_context.get("tenant_id")),
            "role_profile": role_profile,
            "role_view": role_view,
            "route_context": route,
            "suggestion_chips": chips,
            "scope": {
                "sessionRole": role_profile,
                "roleView": role_view,
                "roleLabel": str(role_meta.get("label") or "User"),
                "bodhHint": str(role_meta.get("hint") or "Scoped guidance within active role boundaries."),
                "tenantKey": tenant_db_name,
                "businessContexts": ["default"],
                "enabledModules": enabled_modules,
                "canPinArtifacts": role_view not in {"viewer", "ai_agent"},
            },
            "suggestions": suggestion_objects,
            "terminologyPack": terminology_pack,
            "retentionPolicy": retention_policy,
            # Legacy compatibility keys used by existing Kalptree pages.
            "terminology_pack": terminology_pack["key"],
            "retention_policy": {
                "default_days": retention_policy["sessionTtlDays"],
                "ephemeral_default": True,
                "pin_required_for_long_retention": True,
            },
        }

    @staticmethod
    def _suggestion_chips(route_context: str) -> list[str]:
        return kb_suggestion_chips(route_context)

    @staticmethod
    def _field_value(message: str, keys: list[str]) -> str | None:
        return kb_field_value(message, keys)

    @staticmethod
    def _extract_limit(message: str, default: int = 8, min_value: int = 1, max_value: int = 20) -> int:
        return kb_extract_limit(message, default=default, min_value=min_value, max_value=max_value)

    @staticmethod
    def _extract_status(message: str, allowed: list[str]) -> str | None:
        return kb_extract_status(message, allowed)

    @staticmethod
    def _parse_product_name(message: str) -> str | None:
        return kb_parse_product_name(message)

    @staticmethod
    def _parse_category_name(message: str) -> str | None:
        return kb_parse_category_name(message)

    @staticmethod
    def _parse_order_customer_name(message: str) -> str | None:
        return kb_parse_order_customer_name(message)

    @staticmethod
    def _product_preview(row: dict[str, Any]) -> dict[str, Any]:
        return kb_product_preview(row)

    @staticmethod
    def _order_preview(row: dict[str, Any]) -> dict[str, Any]:
        return kb_order_preview(row)

    @staticmethod
    def _category_preview(row: dict[str, Any]) -> dict[str, Any]:
        return kb_category_preview(row)

    async def _tenant_operational_snapshot(self, tenant_db_name: str) -> dict[str, Any]:
        tenant_db = self._client[tenant_db_name]
        try:
            products_total = await tenant_db["products"].count_documents({})
            categories_total = await tenant_db["categories"].count_documents({})
            orders_total = await tenant_db["orders"].count_documents({})
            pending_orders = await tenant_db["orders"].count_documents({"status": {"$in": ["pending", "processing"]}})
            website_builds = await tenant_db["generated_websites"].count_documents({})
        except Exception:
            return {
                "products_total": 0,
                "categories_total": 0,
                "orders_total": 0,
                "pending_orders": 0,
                "website_builds": 0,
            }

        latest_order = await tenant_db["orders"].find_one(
            {},
            sort=[("updatedAt", DESCENDING), ("createdAt", DESCENDING), ("_id", DESCENDING)],
        )
        latest_order_number = ""
        latest_order_status = ""
        if isinstance(latest_order, dict):
            latest_order_number = str(latest_order.get("orderNumber") or "")
            latest_order_status = str(latest_order.get("status") or "")

        return {
            "products_total": int(products_total or 0),
            "categories_total": int(categories_total or 0),
            "orders_total": int(orders_total or 0),
            "pending_orders": int(pending_orders or 0),
            "website_builds": int(website_builds or 0),
            "latest_order_number": latest_order_number,
            "latest_order_status": latest_order_status,
        }

    async def _resolve_category_ids(self, *, tenant_db_name: str, hint: str | None) -> list[str]:
        token = _slug_token(hint or "")
        if not token:
            return []
        tenant_db = self._client[tenant_db_name]
        query = {
            "$or": [
                {"slug": token},
                {"name": {"$regex": f"^{re.escape(str(hint or '').strip())}$", "$options": "i"}},
            ]
        }
        rows = await tenant_db["categories"].find(query, {"_id": 1}).limit(5).to_list(length=5)
        return [str(item.get("_id")) for item in rows if item.get("_id") is not None]

    @staticmethod
    def _extract_product_reference(message: str) -> str | None:
        return kb_extract_product_reference(message)

    @staticmethod
    def _extract_category_reference(message: str) -> str | None:
        return kb_extract_category_reference(message)

    @staticmethod
    def _extract_order_reference(message: str) -> str | None:
        return kb_extract_order_reference(message)

    async def _resolve_product_target(self, *, tenant_db_name: str, reference: str | None) -> dict[str, Any] | None:
        ref = str(reference or "").strip()
        if not ref:
            return None
        tenant_db = self._client[tenant_db_name]
        clauses: list[dict[str, Any]] = [
            {"sku": {"$regex": f"^{re.escape(ref)}$", "$options": "i"}},
            {"name": {"$regex": f"^{re.escape(ref)}$", "$options": "i"}},
        ]
        if ObjectId.is_valid(ref):
            clauses.insert(0, {"_id": ObjectId(ref)})
        row = await tenant_db["products"].find_one({"$or": clauses})
        if not row:
            row = await tenant_db["products"].find_one(
                {
                    "$or": [
                        {"name": {"$regex": re.escape(ref), "$options": "i"}},
                        {"sku": {"$regex": re.escape(ref), "$options": "i"}},
                    ]
                },
                sort=[("updatedAt", DESCENDING), ("createdAt", DESCENDING), ("_id", DESCENDING)],
            )
        if not row:
            return None
        return {
            "id": str(row.get("_id") or ""),
            "name": str(row.get("name") or ""),
            "sku": str(row.get("sku") or ""),
        }

    async def _resolve_category_target(self, *, tenant_db_name: str, reference: str | None) -> dict[str, Any] | None:
        ref = str(reference or "").strip()
        if not ref:
            return None
        token = _slug_token(ref)
        tenant_db = self._client[tenant_db_name]
        clauses: list[dict[str, Any]] = [
            {"slug": token},
            {"name": {"$regex": f"^{re.escape(ref)}$", "$options": "i"}},
        ]
        if ObjectId.is_valid(ref):
            clauses.insert(0, {"_id": ObjectId(ref)})
        row = await tenant_db["categories"].find_one({"$or": clauses})
        if not row:
            row = await tenant_db["categories"].find_one(
                {
                    "$or": [
                        {"name": {"$regex": re.escape(ref), "$options": "i"}},
                        {"slug": {"$regex": re.escape(token), "$options": "i"}},
                    ]
                },
                sort=[("updatedAt", DESCENDING), ("createdAt", DESCENDING), ("_id", DESCENDING)],
            )
        if not row:
            return None
        return {
            "id": str(row.get("_id") or ""),
            "name": str(row.get("name") or ""),
            "slug": str(row.get("slug") or ""),
            "type": str(row.get("type") or ""),
        }

    async def _resolve_order_target(self, *, tenant_db_name: str, reference: str | None) -> dict[str, Any] | None:
        ref = str(reference or "").strip()
        if not ref:
            return None
        tenant_db = self._client[tenant_db_name]
        clauses: list[dict[str, Any]] = [
            {"orderNumber": {"$regex": f"^{re.escape(ref)}$", "$options": "i"}},
            {"customer.email": {"$regex": f"^{re.escape(ref)}$", "$options": "i"}},
            {"customer.name": {"$regex": f"^{re.escape(ref)}$", "$options": "i"}},
        ]
        if ObjectId.is_valid(ref):
            clauses.insert(0, {"_id": ObjectId(ref)})
        row = await tenant_db["orders"].find_one({"$or": clauses})
        if not row:
            row = await tenant_db["orders"].find_one(
                {
                    "$or": [
                        {"orderNumber": {"$regex": re.escape(ref), "$options": "i"}},
                        {"customer.email": {"$regex": re.escape(ref), "$options": "i"}},
                        {"customer.name": {"$regex": re.escape(ref), "$options": "i"}},
                    ]
                },
                sort=[("updatedAt", DESCENDING), ("createdAt", DESCENDING), ("_id", DESCENDING)],
            )
        if not row:
            return None
        customer = row.get("customer") if isinstance(row.get("customer"), dict) else {}
        return {
            "id": str(row.get("_id") or ""),
            "orderNumber": str(row.get("orderNumber") or ""),
            "status": str(row.get("status") or ""),
            "customerName": str(customer.get("name") or ""),
            "customerEmail": str(customer.get("email") or ""),
        }

    @staticmethod
    def _is_confirm_message(message: str) -> bool:
        return kb_is_confirm_message(message)

    @staticmethod
    def _is_cancel_message(message: str) -> bool:
        return kb_is_cancel_message(message)

    async def _execute_pending_action(
        self,
        *,
        pending_action: dict[str, Any],
        tenant_db_name: str,
        auth_context: dict[str, Any],
    ) -> dict[str, Any]:
        kind = str(pending_action.get("kind") or "").strip()
        target_id = str(pending_action.get("target_id") or "").strip()
        tenant_route = f"/workspace/{tenant_db_name}"
        commerce = get_commerce_service()
        requested_by = str(auth_context.get("username") or "kalpbodh")

        if not kind or not target_id:
            return {
                "answer": "I could not execute the pending action because its context is incomplete.",
                "suggestions": ["Retry delete command with explicit id", "Show products", "Show orders"],
                "action": {"type": "confirm.execute", "status": "error", "summary": "Pending action context missing.", "route": tenant_route},
                "_clear_pending_action": True,
            }

        if kind == "delete_product":
            await commerce.delete_product(tenant_id=tenant_db_name, product_id=target_id)
            summary = f"Deleted product {str(pending_action.get('target_label') or target_id)}."
            return {
                "answer": summary,
                "suggestions": ["Show products", "Create product name: Sample Tee sku: SAMP-TEE-01 price: 999"],
                "action": {
                    "type": "commerce.products.delete",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/products",
                    "data": {"id": target_id},
                },
                "_clear_pending_action": True,
            }

        if kind == "delete_category":
            await commerce.delete_category(tenant_id=tenant_db_name, category_id=target_id)
            summary = f"Deleted category {str(pending_action.get('target_label') or target_id)}."
            return {
                "answer": summary,
                "suggestions": ["Show categories", "Create category name: Summer Collection type: product"],
                "action": {
                    "type": "commerce.categories.delete",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/categories",
                    "data": {"id": target_id},
                },
                "_clear_pending_action": True,
            }

        if kind == "delete_order":
            await commerce.delete_order(tenant_id=tenant_db_name, order_id=target_id)
            summary = f"Deleted order {str(pending_action.get('target_label') or target_id)}."
            return {
                "answer": summary,
                "suggestions": ["Show orders", "Show pending orders"],
                "action": {
                    "type": "commerce.orders.delete",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/orders",
                    "data": {"id": target_id},
                },
                "_clear_pending_action": True,
            }

        if kind == "update_order_status":
            new_status = str(pending_action.get("next_status") or "").strip().lower()
            updated = await commerce.update_order(
                tenant_id=tenant_db_name,
                order_id=target_id,
                payload={"status": new_status},
                requested_by=requested_by,
            )
            preview = self._order_preview(updated)
            summary = f"Updated order {preview.get('orderNumber') or target_id} to status '{preview.get('status')}'."
            return {
                "answer": summary,
                "suggestions": ["Show pending orders", "Show fulfilled orders", "Open order module"],
                "action": {
                    "type": "commerce.orders.update_status",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/orders",
                    "data": preview,
                },
                "_clear_pending_action": True,
            }

        return {
            "answer": "I could not execute the pending action because the action kind is unsupported.",
            "suggestions": ["Show products", "Show orders", "Show categories"],
            "action": {"type": "confirm.execute", "status": "error", "summary": f"Unsupported action kind '{kind}'.", "route": tenant_route},
            "_clear_pending_action": True,
        }

    async def _try_dynamic_action(
        self,
        *,
        message: str,
        tenant_db_name: str,
        role: str,
        auth_context: dict[str, Any],
    ) -> dict[str, Any] | None:
        text = str(message or "").strip()
        q = text.lower()
        if not text or q.startswith("/"):
            return None

        write_allowed = can_write_role(role, auth_context.get("tenant_id"))
        commerce = get_commerce_service()
        tenant_route = f"/workspace/{tenant_db_name}"

        product_statuses = ["active", "draft", "archived", "inactive"]
        order_statuses = ["pending", "processing", "paid", "fulfilled", "shipped", "cancelled", "refunded", "failed", "draft"]
        category_types = ["product", "blog", "portfolio"]

        is_product_create = bool(re.search(r"\b(create|add|new)\b.*\bproduct\b", q))
        is_product_delete = bool(re.search(r"\b(delete|remove)\b.*\bproduct\b", q))
        is_product_list = bool(
            re.search(r"\b(list|show|check|view|count)\b.*\bproducts?\b", q)
            or re.search(r"\bproducts?\b.*\b(list|count)\b", q)
            or "how many products" in q
        )
        is_order_create = bool(re.search(r"\b(create|add|new)\b.*\border\b", q))
        is_order_delete = bool(re.search(r"\b(delete|remove)\b.*\borders?\b", q))
        is_order_list = bool(
            re.search(r"\b(list|show|check|view|count)\b.*\borders?\b", q)
            or re.search(r"\borders?\b.*\b(list|count)\b", q)
            or "how many orders" in q
            or "pending orders" in q
        )
        requested_order_status = self._extract_status(q, order_statuses)
        is_order_status_update = bool(
            "order" in q
            and requested_order_status
            and (re.search(r"\b(update|set|mark|change)\b", q) or "status" in q)
            and not is_order_create
            and not is_order_list
        )
        is_category_create = bool(re.search(r"\b(create|add|new)\b.*\bcategory\b", q))
        is_category_delete = bool(re.search(r"\b(delete|remove)\b.*\bcategory\b", q))
        is_category_list = bool(
            re.search(r"\b(list|show|check|view|count)\b.*\bcategories\b", q)
            or re.search(r"\bcategories\b.*\b(list|count)\b", q)
            or "how many categories" in q
        )

        action_requested = (
            is_product_create
            or is_product_delete
            or is_product_list
            or is_order_create
            or is_order_delete
            or is_order_status_update
            or is_order_list
            or is_category_create
            or is_category_delete
            or is_category_list
        )
        if not action_requested:
            return None

        if role == "super_admin" and tenant_db_name == self._master_db_name:
            return {
                "answer": "You are in platform scope. Switch to a tenant context before running catalog/order actions.",
                "suggestions": [
                    "Set tenant context and retry create product",
                    "Set tenant context and check pending orders",
                    "Open /admin/businesses",
                ],
                "action": {
                    "type": "context.required",
                    "status": "blocked",
                    "summary": "Tenant context is required for commerce operations.",
                    "route": "/admin/businesses",
                },
            }

        if is_product_delete:
            if not write_allowed:
                return {
                    "answer": "Your current role is read-only, so I cannot delete products.",
                    "suggestions": ["Switch role context", "Show products", "Open product module"],
                    "action": {
                        "type": "commerce.products.delete",
                        "status": "denied",
                        "summary": "Write permission required to delete products.",
                        "route": f"{tenant_route}/products",
                    },
                }
            product_ref = self._extract_product_reference(text)
            target = await self._resolve_product_target(tenant_db_name=tenant_db_name, reference=product_ref)
            if not target:
                return {
                    "answer": "I could not find that product. Provide product id, sku, or exact name.",
                    "suggestions": ["Delete product sku: SAMP-TEE-01", "Show products top 10", "cancel"],
                    "action": {
                        "type": "commerce.products.delete",
                        "status": "needs_input",
                        "summary": "Product not found for deletion.",
                        "route": f"{tenant_route}/products",
                    },
                }
            label = f"{target.get('name') or target.get('id')} ({target.get('sku') or 'no-sku'})"
            return {
                "answer": f"I found product {label}. This action is destructive. Reply 'confirm' to delete or 'cancel' to abort.",
                "suggestions": ["confirm", "cancel", "Show products top 10"],
                "action": {
                    "type": "commerce.products.delete",
                    "status": "confirm_required",
                    "summary": f"Confirmation required to delete product {label}.",
                    "route": f"{tenant_route}/products",
                    "data": target,
                },
                "_pending_action": {
                    "kind": "delete_product",
                    "tenant_key": tenant_db_name,
                    "target_id": target.get("id"),
                    "target_label": label,
                    "route": f"{tenant_route}/products",
                    "created_at": _utc_now(),
                    "expires_at": _utc_now() + timedelta(minutes=15),
                },
            }

        if is_order_delete:
            if not write_allowed:
                return {
                    "answer": "Your current role is read-only, so I cannot delete orders.",
                    "suggestions": ["Switch role context", "Show orders", "Open order module"],
                    "action": {
                        "type": "commerce.orders.delete",
                        "status": "denied",
                        "summary": "Write permission required to delete orders.",
                        "route": f"{tenant_route}/orders",
                    },
                }
            order_ref = self._extract_order_reference(text)
            target = await self._resolve_order_target(tenant_db_name=tenant_db_name, reference=order_ref)
            if not target:
                return {
                    "answer": "I could not find that order. Provide order id or order number.",
                    "suggestions": ["Delete order number: ORD-0001", "Show orders top 10", "cancel"],
                    "action": {
                        "type": "commerce.orders.delete",
                        "status": "needs_input",
                        "summary": "Order not found for deletion.",
                        "route": f"{tenant_route}/orders",
                    },
                }
            label = str(target.get("orderNumber") or target.get("id") or "")
            return {
                "answer": f"I found order {label}. This action is destructive. Reply 'confirm' to delete or 'cancel' to abort.",
                "suggestions": ["confirm", "cancel", "Show orders top 10"],
                "action": {
                    "type": "commerce.orders.delete",
                    "status": "confirm_required",
                    "summary": f"Confirmation required to delete order {label}.",
                    "route": f"{tenant_route}/orders",
                    "data": target,
                },
                "_pending_action": {
                    "kind": "delete_order",
                    "tenant_key": tenant_db_name,
                    "target_id": target.get("id"),
                    "target_label": label,
                    "route": f"{tenant_route}/orders",
                    "created_at": _utc_now(),
                    "expires_at": _utc_now() + timedelta(minutes=15),
                },
            }

        if is_category_delete:
            if not write_allowed:
                return {
                    "answer": "Your current role is read-only, so I cannot delete categories.",
                    "suggestions": ["Switch role context", "Show categories", "Open category module"],
                    "action": {
                        "type": "commerce.categories.delete",
                        "status": "denied",
                        "summary": "Write permission required to delete categories.",
                        "route": f"{tenant_route}/categories",
                    },
                }
            category_ref = self._extract_category_reference(text)
            target = await self._resolve_category_target(tenant_db_name=tenant_db_name, reference=category_ref)
            if not target:
                return {
                    "answer": "I could not find that category. Provide category id, slug, or exact name.",
                    "suggestions": ["Delete category slug: summer-collection", "Show categories top 10", "cancel"],
                    "action": {
                        "type": "commerce.categories.delete",
                        "status": "needs_input",
                        "summary": "Category not found for deletion.",
                        "route": f"{tenant_route}/categories",
                    },
                }
            label = f"{target.get('name') or target.get('id')} ({target.get('slug') or 'no-slug'})"
            return {
                "answer": f"I found category {label}. This action is destructive. Reply 'confirm' to delete or 'cancel' to abort.",
                "suggestions": ["confirm", "cancel", "Show categories top 10"],
                "action": {
                    "type": "commerce.categories.delete",
                    "status": "confirm_required",
                    "summary": f"Confirmation required to delete category {label}.",
                    "route": f"{tenant_route}/categories",
                    "data": target,
                },
                "_pending_action": {
                    "kind": "delete_category",
                    "tenant_key": tenant_db_name,
                    "target_id": target.get("id"),
                    "target_label": label,
                    "route": f"{tenant_route}/categories",
                    "created_at": _utc_now(),
                    "expires_at": _utc_now() + timedelta(minutes=15),
                },
            }

        if is_order_status_update:
            if not write_allowed:
                return {
                    "answer": "Your current role is read-only, so I cannot update order status.",
                    "suggestions": ["Switch role context", "Show orders", "Open order module"],
                    "action": {
                        "type": "commerce.orders.update_status",
                        "status": "denied",
                        "summary": "Write permission required to update order status.",
                        "route": f"{tenant_route}/orders",
                    },
                }
            next_status = requested_order_status or ""
            order_ref = self._extract_order_reference(text)
            target = await self._resolve_order_target(tenant_db_name=tenant_db_name, reference=order_ref)
            if not target:
                return {
                    "answer": "I could not find that order to update. Provide order id or order number.",
                    "suggestions": ["Mark order ORD-0001 as shipped", "Show pending orders", "cancel"],
                    "action": {
                        "type": "commerce.orders.update_status",
                        "status": "needs_input",
                        "summary": "Order not found for status update.",
                        "route": f"{tenant_route}/orders",
                    },
                }
            if not next_status:
                return {
                    "answer": "Please provide the target status (pending, processing, paid, fulfilled, shipped, cancelled, refunded, failed).",
                    "suggestions": ["Mark order ORD-0001 as shipped", "Set order ORD-0001 status: fulfilled"],
                    "action": {
                        "type": "commerce.orders.update_status",
                        "status": "needs_input",
                        "summary": "Missing order status.",
                        "route": f"{tenant_route}/orders",
                    },
                }
            updated = await commerce.update_order(
                tenant_id=tenant_db_name,
                order_id=str(target.get("id") or ""),
                payload={"status": next_status},
                requested_by=str(auth_context.get("username") or "kalpbodh"),
            )
            preview = self._order_preview(updated)
            label = str(preview.get("orderNumber") or target.get("id") or "")
            summary = f"Updated order {label} to status '{preview.get('status')}'."
            return {
                "answer": summary,
                "suggestions": ["Show orders top 10", "Show pending orders", "Open order module"],
                "action": {
                    "type": "commerce.orders.update_status",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/orders",
                    "data": preview,
                },
            }

        if is_product_list:
            status_filter = self._extract_status(q, product_statuses)
            search_filter = self._field_value(text, ["q", "search", "query", "name", "sku"])
            if not search_filter:
                search_match = re.search(r"\bproducts?\s+(?:for|named|called)\s+([^,\n;]+)", text, flags=re.IGNORECASE)
                if search_match:
                    search_filter = str(search_match.group(1)).strip()
            limit = self._extract_limit(text, default=8, max_value=25)
            result = await commerce.list_products(
                tenant_id=tenant_db_name,
                q=search_filter,
                status=status_filter,
                limit=limit,
                skip=0,
            )
            items = [self._product_preview(row) for row in (result.get("items") or [])[:8]]
            total = int(result.get("total") or len(items))
            summary = f"Found {total} product(s)"
            if status_filter:
                summary += f" with status '{status_filter}'"
            if search_filter:
                summary += f" matching '{search_filter}'"
            summary += "."
            return {
                "answer": summary + " I pulled live data from your tenant catalog.",
                "suggestions": [
                    "Create product name: Sample Tee sku: SAMP-TEE-01 price: 999",
                    "Show active products top 5",
                    "Open product module",
                ],
                "action": {
                    "type": "commerce.products.list",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/products",
                    "items": items,
                    "meta": {"total": total, "limit": limit, "status": status_filter, "query": search_filter},
                },
            }

        if is_product_create:
            if not write_allowed:
                return {
                    "answer": "Your current role is read-only, so I cannot create products. Switch to Tenant Owner/Admin/Staff role context.",
                    "suggestions": ["Switch role context to tenant_owner", "Show products", f"Open {tenant_route}/products"],
                    "action": {
                        "type": "commerce.products.create",
                        "status": "denied",
                        "summary": "Write permission required to create products.",
                        "route": f"{tenant_route}/products",
                    },
                }
            name = self._parse_product_name(text)
            if not name:
                return {
                    "answer": "To create a product, provide at least a name. Example: create product name: Summer Shirt sku: SUM-SHIRT-01 price: 1499",
                    "suggestions": [
                        "Create product name: Summer Shirt sku: SUM-SHIRT-01 price: 1499",
                        "Create product called Premium Hoodie price 2499",
                    ],
                    "action": {
                        "type": "commerce.products.create",
                        "status": "needs_input",
                        "summary": "Missing product name.",
                        "route": f"{tenant_route}/products",
                    },
                }
            sku = self._field_value(text, ["sku", "code"])
            if not sku:
                base = (_slug_token(name) or "product").replace("-", "").upper()[:8]
                sku = f"{base}-{uuid4().hex[:4].upper()}"
            price_raw = self._field_value(text, ["price", "mrp", "amount"])
            price = _extract_decimal(price_raw or text)
            status = self._extract_status(q, product_statuses) or "draft"
            category_hint = self._field_value(text, ["category", "category_name"])
            category_ids = await self._resolve_category_ids(tenant_db_name=tenant_db_name, hint=category_hint)
            payload = {
                "name": name,
                "sku": sku,
                "price": float(price or 0.0),
                "status": status,
                "categoryIds": category_ids,
                "description": self._field_value(text, ["description", "desc"]) or "",
            }
            created = await commerce.create_product(
                tenant_id=tenant_db_name,
                payload=payload,
                requested_by=str(auth_context.get("username") or "kalpbodh"),
            )
            preview = self._product_preview(created)
            summary = f"Created product '{preview['name']}' (SKU: {preview['sku']}) successfully."
            return {
                "answer": summary,
                "suggestions": [
                    "Show products",
                    "Create another product",
                    "Open product module",
                ],
                "action": {
                    "type": "commerce.products.create",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/products",
                    "data": preview,
                },
            }

        if is_order_list:
            status_filter = self._extract_status(q, order_statuses)
            if "pending orders" in q and not status_filter:
                status_filter = "pending"
            search_filter = self._field_value(text, ["q", "search", "query", "order", "order_number", "customer"])
            if search_filter and search_filter.lower() in {"status", "list", "orders"}:
                search_filter = None
            if not search_filter:
                token_match = re.search(r"\border\s*(?:#|number|id)?\s*[:=]?\s*([A-Za-z0-9_-]{4,40})", text, flags=re.IGNORECASE)
                if token_match:
                    search_filter = str(token_match.group(1)).strip()
            limit = self._extract_limit(text, default=8, max_value=25)
            result = await commerce.list_orders(
                tenant_id=tenant_db_name,
                q=search_filter,
                status=status_filter,
                limit=limit,
                skip=0,
            )
            items = [self._order_preview(row) for row in (result.get("items") or [])[:8]]
            total = int(result.get("total") or len(items))
            summary = f"Found {total} order(s)"
            if status_filter:
                summary += f" with status '{status_filter}'"
            if search_filter:
                summary += f" matching '{search_filter}'"
            summary += "."
            return {
                "answer": summary + " This is live tenant order data.",
                "suggestions": [
                    "Create order for John email john@example.com total 1499",
                    "Show pending orders",
                    "Open order module",
                ],
                "action": {
                    "type": "commerce.orders.list",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/orders",
                    "items": items,
                    "meta": {"total": total, "limit": limit, "status": status_filter, "query": search_filter},
                },
            }

        if is_order_create:
            if not write_allowed:
                return {
                    "answer": "Your current role is read-only, so I cannot create orders. Switch to a write-enabled role context.",
                    "suggestions": ["Switch role context", "Show orders", "Open order module"],
                    "action": {
                        "type": "commerce.orders.create",
                        "status": "denied",
                        "summary": "Write permission required to create orders.",
                        "route": f"{tenant_route}/orders",
                    },
                }
            customer_email = _extract_email(text)
            customer_name = self._parse_order_customer_name(text) or "Walk-in Customer"
            total_raw = self._field_value(text, ["total", "amount", "price"])
            total = _extract_decimal(total_raw or text)
            status = self._extract_status(q, order_statuses) or "pending"
            order_number = self._field_value(text, ["order_number", "order", "number"])
            payload = {
                "orderNumber": order_number or f"ORD-{uuid4().hex[:8].upper()}",
                "status": status,
                "customer": {"name": customer_name, "email": customer_email or "", "phone": ""},
                "items": [],
                "total": float(total or 0.0),
                "notes": self._field_value(text, ["notes", "note"]) or "",
            }
            created = await commerce.create_order(
                tenant_id=tenant_db_name,
                payload=payload,
                requested_by=str(auth_context.get("username") or "kalpbodh"),
            )
            preview = self._order_preview(created)
            summary = f"Created order {preview['orderNumber']} with status '{preview['status']}'."
            return {
                "answer": summary,
                "suggestions": ["Show orders", "Show pending orders", "Open order module"],
                "action": {
                    "type": "commerce.orders.create",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/orders",
                    "data": preview,
                },
            }

        if is_category_list:
            type_filter = self._extract_status(q, category_types)
            search_filter = self._field_value(text, ["q", "search", "query", "name"])
            limit = self._extract_limit(text, default=8, max_value=25)
            result = await commerce.list_categories(
                tenant_id=tenant_db_name,
                q=search_filter,
                category_type=type_filter,
                include_counts=True,
                limit=limit,
                skip=0,
            )
            items = [self._category_preview(row) for row in (result.get("items") or [])[:8]]
            total = int(result.get("total") or len(items))
            summary = f"Found {total} categor(y/ies)"
            if type_filter:
                summary += f" of type '{type_filter}'"
            if search_filter:
                summary += f" matching '{search_filter}'"
            summary += "."
            return {
                "answer": summary + " Categories are fetched live from tenant data.",
                "suggestions": ["Create category name: Summer Collection type: product", "Show categories type: product", "Open category module"],
                "action": {
                    "type": "commerce.categories.list",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/categories",
                    "items": items,
                    "meta": {"total": total, "limit": limit, "type": type_filter, "query": search_filter},
                },
            }

        if is_category_create:
            if not write_allowed:
                return {
                    "answer": "Your current role is read-only, so I cannot create categories.",
                    "suggestions": ["Switch role context", "Show categories", "Open category module"],
                    "action": {
                        "type": "commerce.categories.create",
                        "status": "denied",
                        "summary": "Write permission required to create categories.",
                        "route": f"{tenant_route}/categories",
                    },
                }
            name = self._parse_category_name(text)
            if not name:
                return {
                    "answer": "To create a category, provide a category name. Example: create category name: Summer Collection type: product",
                    "suggestions": [
                        "Create category name: Summer Collection type: product",
                        "Create category called Winter Collection",
                    ],
                    "action": {
                        "type": "commerce.categories.create",
                        "status": "needs_input",
                        "summary": "Missing category name.",
                        "route": f"{tenant_route}/categories",
                    },
                }
            category_type = self._extract_status(q, category_types) or "product"
            payload = {
                "name": name,
                "type": category_type,
                "status": self._extract_status(q, ["active", "draft", "archived"]) or "active",
                "description": self._field_value(text, ["description", "desc"]) or "",
            }
            created = await commerce.create_category(
                tenant_id=tenant_db_name,
                payload=payload,
                requested_by=str(auth_context.get("username") or "kalpbodh"),
            )
            preview = self._category_preview(created)
            summary = f"Created category '{preview['name']}' ({preview['type']})."
            return {
                "answer": summary,
                "suggestions": ["Show categories", "Create another category", "Open category module"],
                "action": {
                    "type": "commerce.categories.create",
                    "status": "success",
                    "summary": summary,
                    "route": f"{tenant_route}/categories",
                    "data": preview,
                },
            }

        return None

    async def list_sessions(
        self,
        *,
        tenant_id: str | None,
        auth_context: dict[str, Any],
        limit: int = 50,
        skip: int = 0,
    ) -> dict[str, Any]:
        tenant_db_name = self._tenant_db_name(tenant_id, auth_context)
        role_view = self._active_role_view(auth_context)
        await self._ensure_indexes_for_db(tenant_db_name)
        interactions, _messages = self._collections_for(tenant_db_name)
        query = self._session_query(tenant_db_name=tenant_db_name, role_view=role_view)
        total = await interactions.count_documents(query)
        items = await (
            interactions.find(query, {"_id": 0})
            .sort("updated_at", DESCENDING)
            .skip(max(0, int(skip)))
            .limit(max(1, min(int(limit), 200)))
            .to_list(length=max(1, min(int(limit), 200)))
        )
        return {
            "tenant_id": tenant_db_name,
            "tenantKey": tenant_db_name,
            "role_view": role_view,
            "total": total,
            "items": items,
            "sessions": items,
        }

    async def create_session(
        self,
        *,
        tenant_id: str | None,
        title: str | None,
        route_context: str | None,
        tags: list[str] | None,
        context_tags: list[str] | None,
        session_ttl_days: int | None,
        auth_context: dict[str, Any],
    ) -> dict[str, Any]:
        tenant_db_name = self._tenant_db_name(tenant_id, auth_context)
        role_view = self._active_role_view(auth_context)
        await self._ensure_indexes_for_db(tenant_db_name)
        interactions, _messages = self._collections_for(tenant_db_name)
        now = _utc_now()
        session_id = f"kb_{uuid4().hex[:12]}"
        username = str(auth_context.get("username") or "unknown")
        ttl_days = max(1, min(int(session_ttl_days or 7), 30))
        expires_at = _add_days(now, ttl_days)
        safe_tags = sorted({str(tag).strip() for tag in (tags or []) if str(tag).strip()})
        safe_context_tags = sorted({str(tag).strip() for tag in (context_tags or []) if str(tag).strip()})
        row = {
            "session_id": session_id,
            "tenant_key": tenant_db_name,
            "title": _session_title_from_text(title or "New KalpBodh Session"),
            "status": "active",
            "route_context": str(route_context or "").strip() or None,
            "role_view": role_view,
            "tags": safe_tags,
            "context_tags": safe_context_tags,
            "created_at": now,
            "updated_at": now,
            "last_message_at": now,
            "expires_at": expires_at,
            "created_by": username,
            "message_count": 0,
            "last_user_message": None,
            "last_assistant_message": None,
            "role_profile": normalize_role_profile(
                auth_context.get("role_profile") or auth_context.get("role"),
                auth_context.get("tenant_id"),
            ),
        }
        await interactions.insert_one(row)
        out = {**row}
        return {"tenant_id": tenant_db_name, "tenantKey": tenant_db_name, "session": out}

    async def list_messages(
        self,
        *,
        tenant_id: str | None,
        session_id: str,
        auth_context: dict[str, Any],
        limit: int = 200,
    ) -> dict[str, Any]:
        tenant_db_name = self._tenant_db_name(tenant_id, auth_context)
        role_view = self._active_role_view(auth_context)
        await self._ensure_indexes_for_db(tenant_db_name)
        interactions, messages = self._collections_for(tenant_db_name)
        session_query = self._session_query(session_id=session_id, tenant_db_name=tenant_db_name, role_view=role_view)
        session = await interactions.find_one(session_query, {"_id": 0})
        if not session:
            raise LookupError(f"Session '{session_id}' not found")

        items = await (
            messages.find(
                {
                    "session_id": session_id,
                    "$and": [
                        {"$or": [{"tenant_key": tenant_db_name}, {"tenant_key": {"$exists": False}}]},
                        {
                            "$or": [
                                {"role_view": role_view},
                                {"role_view": {"$exists": False}},
                                {"role_profile": role_view},
                            ]
                        },
                    ],
                },
                {"_id": 0},
            )
            .sort("created_at", ASCENDING)
            .limit(max(1, min(int(limit), 2000)))
            .to_list(length=max(1, min(int(limit), 2000)))
        )
        return {
            "tenant_id": tenant_db_name,
            "tenantKey": tenant_db_name,
            "role_view": role_view,
            "session": session,
            "count": len(items),
            "items": items,
            "messages": items,
        }

    async def respond(
        self,
        *,
        tenant_id: str | None,
        session_id: str | None,
        message: str,
        route_context: str | None,
        auth_context: dict[str, Any],
        persist: bool = True,
    ) -> dict[str, Any]:
        tenant_db_name = self._tenant_db_name(tenant_id, auth_context)
        role_view = self._active_role_view(auth_context)
        await self._ensure_indexes_for_db(tenant_db_name)
        interactions, messages = self._collections_for(tenant_db_name)

        clean_message = str(message or "").strip()
        if not clean_message:
            raise ValueError("message is required")

        now = _utc_now()
        username = str(auth_context.get("username") or "unknown")
        role = normalize_app_role(auth_context.get("role"), auth_context.get("tenant_id"))
        role_profile = normalize_role_profile(
            auth_context.get("role_profile") or auth_context.get("role"),
            auth_context.get("tenant_id"),
        )

        session_state: dict[str, Any] | None = None
        active_session_id = str(session_id or "").strip()
        if persist and not active_session_id:
            created = await self.create_session(
                tenant_id=tenant_db_name,
                title=_session_title_from_text(clean_message),
                route_context=route_context,
                tags=[],
                context_tags=[],
                session_ttl_days=7,
                auth_context=auth_context,
            )
            active_session_id = str(created["session"]["session_id"])
            session_state = created.get("session") if isinstance(created.get("session"), dict) else None
        elif persist and active_session_id:
            existing = await interactions.find_one(
                self._session_query(
                    session_id=active_session_id,
                    tenant_db_name=tenant_db_name,
                    role_view=role_view,
                ),
                {"_id": 0, "session_id": 1, "pending_action": 1},
            )
            if not existing:
                raise LookupError(f"Session '{active_session_id}' not found")
            session_state = existing

        warnings: list[str] = []
        if role == "super_admin" and tenant_db_name == self._master_db_name:
            warnings.append(
                "You are using platform scope. For tenant-specific guidance, provide tenant_id or switch database context."
            )

        action_payload: dict[str, Any] | None = None
        provider = "fallback-rules"
        model = "kalptree-kalpbodh-v2"
        is_fallback = True
        dynamic_handled = False
        pending_action_to_set: dict[str, Any] | None = None
        clear_pending_action = False

        try:
            dynamic: dict[str, Any] | None = None
            pending_action = None
            if isinstance(session_state, dict):
                pending_action = session_state.get("pending_action") if isinstance(session_state.get("pending_action"), dict) else None

            if pending_action:
                expires_at = pending_action.get("expires_at")
                expires_at_utc = _as_utc(expires_at)
                if expires_at_utc and expires_at_utc < now:
                    clear_pending_action = True
                    dynamic = {
                        "answer": "Pending action expired. Please send the delete/update command again if you still want to run it.",
                        "suggestions": ["Show products", "Show orders", "Show categories"],
                        "action": {
                            "type": "confirm.expired",
                            "status": "cancelled",
                            "summary": "Pending action expired.",
                            "route": f"/workspace/{tenant_db_name}",
                        },
                        "_clear_pending_action": True,
                    }
                elif self._is_cancel_message(clean_message):
                    clear_pending_action = True
                    dynamic = {
                        "answer": "Cancelled. I did not run the pending destructive action.",
                        "suggestions": ["Show products", "Show orders", "Show categories"],
                        "action": {
                            "type": "confirm.cancelled",
                            "status": "cancelled",
                            "summary": "Pending action cancelled by user.",
                            "route": f"/workspace/{tenant_db_name}",
                        },
                        "_clear_pending_action": True,
                    }
                elif self._is_confirm_message(clean_message):
                    clear_pending_action = True
                    dynamic = await self._execute_pending_action(
                        pending_action=pending_action,
                        tenant_db_name=tenant_db_name,
                        auth_context=auth_context,
                    )
                else:
                    pending_label = str(pending_action.get("target_label") or pending_action.get("target_id") or "target")
                    pending_kind = str(pending_action.get("kind") or "destructive action")
                    dynamic = {
                        "answer": (
                            f"You have a pending action ({pending_kind}) for {pending_label}. "
                            "Reply 'confirm' to execute it or 'cancel' to abort."
                        ),
                        "suggestions": ["confirm", "cancel"],
                        "action": {
                            "type": "confirm.pending",
                            "status": "confirm_required",
                            "summary": f"Awaiting confirmation for {pending_kind}.",
                            "route": str(pending_action.get("route") or f"/workspace/{tenant_db_name}"),
                            "data": {
                                "kind": pending_kind,
                                "targetLabel": pending_label,
                            },
                        },
                    }

            if dynamic is None:
                dynamic = await self._try_dynamic_action(
                    message=clean_message,
                    tenant_db_name=tenant_db_name,
                    role=role,
                    auth_context=auth_context,
                )

            if dynamic:
                pending_candidate = dynamic.get("_pending_action") if isinstance(dynamic.get("_pending_action"), dict) else None
                if pending_candidate:
                    pending_action_to_set = pending_candidate
                    clear_pending_action = False
                if bool(dynamic.get("_clear_pending_action")):
                    clear_pending_action = True
                    if not pending_action_to_set:
                        pending_action_to_set = None

                answer = str(dynamic.get("answer") or "").strip() or "Action completed."
                suggestions = list(dynamic.get("suggestions") or [])
                action_payload = dynamic.get("action") if isinstance(dynamic.get("action"), dict) else None
                provider = "kalpbodh-action-engine"
                is_fallback = False
                dynamic_handled = True
            else:
                snapshot = await self._tenant_operational_snapshot(tenant_db_name)
                answer, suggestions = self._assistant_answer(
                    message=clean_message,
                    route_context=route_context,
                    tenant_db_name=tenant_db_name,
                    snapshot=snapshot,
                    role=role,
                )
        except Exception as exc:
            answer = (
                f"I could not complete that operation right now: {exc}. "
                "I can still help you with the exact command payload if you want."
            )
            suggestions = [
                "Show products",
                "Show pending orders",
                "Give me a create-product command format",
            ]
            action_payload = {
                "type": "action.error",
                "status": "error",
                "summary": str(exc),
                "route": f"/workspace/{tenant_db_name}",
            }
            provider = "kalpbodh-action-engine"
            is_fallback = False
            dynamic_handled = True

        if not dynamic_handled:
            action_payload = None

        warning_payload = None
        if warnings:
            warning_payload = {
                "code": "NETWORK_OR_PROVIDER",
                "title": "Scoped platform guidance",
                "message": warnings[0],
                "tenantAction": "Set tenant context for business-specific guidance.",
                "adminAction": "Switch DB/tenant scope before operational decisions.",
                "supportAction": "Capture diagnostics and verify role-view + tenant context.",
                "diagnostics": {
                    "tenantKey": tenant_db_name,
                    "roleView": role_view,
                    "model": model,
                    "provider": provider,
                    "timestamp": _iso(now),
                    "rawMessage": warnings[0],
                },
            }

        if persist and active_session_id:
            expires_at = _add_days(now, 7)
            user_row = {
                "message_id": f"msg_{uuid4().hex[:14]}",
                "session_id": active_session_id,
                "sessionId": active_session_id,
                "tenant_key": tenant_db_name,
                "tenantKey": tenant_db_name,
                "role": "user",
                "content": clean_message,
                "created_at": now,
                "createdAt": now,
                "expires_at": expires_at,
                "expiresAt": expires_at,
                "username": username,
                "role_profile": role_profile,
                "role_view": role_view,
                "roleView": role_view,
                "provider": None,
                "model": None,
                "is_fallback": False,
                "source": "system",
                "route_context": str(route_context or "").strip() or None,
                "metadata": {"actorUserId": username},
            }
            assistant_row = {
                "message_id": f"msg_{uuid4().hex[:14]}",
                "session_id": active_session_id,
                "sessionId": active_session_id,
                "tenant_key": tenant_db_name,
                "tenantKey": tenant_db_name,
                "role": "assistant",
                "content": answer,
                "created_at": now,
                "createdAt": now,
                "expires_at": expires_at,
                "expiresAt": expires_at,
                "username": username,
                "role_profile": role_profile,
                "role_view": role_view,
                "roleView": role_view,
                "provider": provider,
                "model": model,
                "is_fallback": is_fallback,
                "source": "action-engine" if not is_fallback else "fallback",
                "route_context": str(route_context or "").strip() or None,
                "suggestions": suggestions,
                "action": action_payload,
                "warnings": warnings,
                "metadata": {
                    "actorUserId": username,
                    "warning": warning_payload,
                    "usedModel": model,
                    "action": action_payload,
                },
            }
            await messages.insert_many([user_row, assistant_row])
            session_update_set = {
                "updated_at": now,
                "last_message_at": now,
                "expires_at": expires_at,
                "last_user_message": clean_message,
                "last_assistant_message": answer,
                "route_context": str(route_context or "").strip() or None,
                "role_profile": role_profile,
            }
            if pending_action_to_set:
                session_update_set["pending_action"] = pending_action_to_set

            session_update_doc: dict[str, Any] = {
                "$set": session_update_set,
                "$inc": {"message_count": 2},
            }
            if clear_pending_action and not pending_action_to_set:
                session_update_doc["$unset"] = {"pending_action": ""}

            await interactions.update_one(
                self._session_query(
                    session_id=active_session_id,
                    tenant_db_name=tenant_db_name,
                    role_view=role_view,
                ),
                session_update_doc,
                upsert=False,
            )

        return {
            "success": True,
            "tenant_id": tenant_db_name,
            "tenantKey": tenant_db_name,
            "session_id": active_session_id or None,
            "sessionId": active_session_id or None,
            "role_view": role_view,
            "answer": answer,
            "reply": answer,
            "suggestions": suggestions,
            "action": action_payload,
            "provider": provider,
            "model": model,
            "is_fallback": is_fallback,
            "warnings": warnings,
            "warning": warning_payload,
            "message": {
                "sessionId": active_session_id or None,
                "tenantKey": tenant_db_name,
                "role": "assistant",
                "content": answer,
                "source": "action-engine" if not is_fallback else "fallback",
                "createdAt": _iso(now),
                "roleView": role_view,
                "metadata": {
                    "usedModel": model,
                    "warning": warning_payload,
                    "action": action_payload,
                },
            },
        }

    @staticmethod
    def _assistant_answer(
        *,
        message: str,
        route_context: str | None,
        tenant_db_name: str,
        snapshot: dict[str, Any] | None = None,
        role: str = "viewer",
    ) -> tuple[str, list[str]]:
        q = message.strip().lower()
        context = snapshot or {}
        products_total = int(context.get("products_total") or 0)
        categories_total = int(context.get("categories_total") or 0)
        orders_total = int(context.get("orders_total") or 0)
        pending_orders = int(context.get("pending_orders") or 0)
        latest_order_number = str(context.get("latest_order_number") or "")
        latest_order_status = str(context.get("latest_order_status") or "")
        write_hint = (
            "I can execute create actions for products, categories, and orders."
            if can_write_role(role, tenant_db_name)
            else "This role is read-only, so I can audit and plan but not perform write actions."
        )

        if q.startswith("/"):
            return KalpBodhService._terminal_command_response(q, tenant_db_name)

        if any(k in q for k in ("product", "catalog", "order", "category", "commerce")):
            latest_line = ""
            if latest_order_number:
                latest_line = f" Latest order is {latest_order_number} ({latest_order_status or 'unknown'})."
            return (
                (
                    f"Live commerce snapshot for {tenant_db_name}: {products_total} products, {categories_total} categories, "
                    f"{orders_total} orders, {pending_orders} pending/processing."
                    f"{latest_line} {write_hint}"
                ),
                [
                    "Show products top 10",
                    "Show pending orders",
                    "Create product name: Premium Hoodie sku: PM-HOOD-01 price: 2499",
                    "Mark order ORD-0001 as shipped",
                ],
            )

        if any(k in q for k in ("train", "agent", "knowledge", "chroma", "embedding")):
            return (
                (
                    "Use AI Training Center V2 flow: create source, map agents, run sync, verify indexed docs/chunks, "
                    "then validate with retrieval queries before production usage."
                ),
                [
                    "Open /ai-training",
                    "Add source and map one or more agents",
                    "Run sync and verify docs/chunks > 0",
                ],
            )

        if any(k in q for k in ("workflow", "orchestrator", "node", "edge", "run")):
            return (
                (
                    "In orchestrator, validate first, then run. If failures happen, replay the last successful run and compare node-level diffs."
                ),
                [
                    "Open /orchestrator",
                    "Run validation before execute",
                    "Use run history + replay for recovery",
                ],
            )

        if any(k in q for k in ("website", "publish", "rollback", "landing")):
            return (
                (
                    "Website operations should follow: generate -> QA review -> publish (staging first) -> production promote -> rollback plan ready."
                ),
                [
                    "Open workspace website preview",
                    "Review QA score/issues",
                    "Publish staging before production",
                ],
            )

        if any(k in q for k in ("db", "database", "collection", "schema", "mongo")):
            return (
                (
                    "For database checks, run schema visualization, inspect orphan/empty collections, and confirm critical indexes before data-heavy operations."
                ),
                [
                    "Open /dashboard",
                    "Inspect collection graph",
                    "Check indexes on high-query collections",
                ],
            )

        if any(k in q for k in ("role", "permission", "access", "scope", "admin")):
            return (
                (
                    "Use role context switcher for UI down-scope checks and keep API privileges token-based. "
                    "Platform routes should stay restricted to platform profiles."
                ),
                [
                    "Test with Role Context switcher",
                    "Verify /admin/* route guards",
                    "Use viewer/ai_agent for read-only validation",
                ],
            )

        route = str(route_context or "").strip() or "current route"
        latest_line = ""
        if latest_order_number:
            latest_line = f" Latest order: {latest_order_number} ({latest_order_status or 'unknown'})."
        return (
            (
                f"I can help from {route}. Live snapshot: {products_total} products, {categories_total} categories, "
                f"{orders_total} orders, {pending_orders} pending.{latest_line} {write_hint}"
            ),
            [
                "Show products",
                "Show pending orders",
                "Create product name: Sample Tee sku: SAMP-TEE-01 price: 999",
                "Delete product sku: SAMP-TEE-01",
            ],
        )

    @staticmethod
    def _terminal_command_response(command: str, tenant_db_name: str) -> tuple[str, list[str]]:
        return kb_terminal_command_response(command, tenant_db_name)

    async def usage_summary(
        self,
        *,
        tenant_id: str | None,
        auth_context: dict[str, Any],
        days: int = 7,
    ) -> dict[str, Any]:
        tenant_db_name = self._tenant_db_name(tenant_id, auth_context)
        await self._ensure_indexes_for_db(tenant_db_name)
        interactions, messages = self._collections_for(tenant_db_name)
        days_normalized = max(1, min(int(days), 30))
        now = _utc_now()
        since = now - timedelta(days=days_normalized - 1)
        range_query = {"$gte": since, "$lte": now}

        tenant_match = {"$or": [{"tenant_key": tenant_db_name}, {"tenant_key": {"$exists": False}}]}
        base_query = {"created_at": range_query, "$and": [tenant_match]}
        total_messages = await messages.count_documents(base_query)
        user_query = {**base_query, "role": "user"}
        assistant_query = {**base_query, "role": "assistant"}
        assistant_messages = await messages.count_documents(assistant_query)
        user_messages = await messages.count_documents(user_query)
        openai_replies = await messages.count_documents({**assistant_query, "provider": "openai"})
        fallback_replies = await messages.count_documents(
            {
                **assistant_query,
                "$or": [
                    {"provider": {"$exists": False}},
                    {"provider": {"$ne": "openai"}},
                ],
            }
        )
        sessions_count = await interactions.count_documents({"created_at": range_query, "$and": [tenant_match]})

        top_users_cursor = messages.aggregate(
            [
                {"$match": assistant_query},
                {"$group": {"_id": "$username", "count": {"$sum": 1}}},
                {"$sort": {"count": -1}},
                {"$limit": 10},
            ]
        )
        top_users_raw = await top_users_cursor.to_list(length=10)
        top_users = [
            {
                "username": str(item.get("_id") or "unknown"),
                "count": int(item.get("count") or 0),
            }
            for item in top_users_raw
        ]

        by_role_raw = await messages.aggregate(
            [
                {"$match": base_query},
                {"$group": {"_id": "$role_view", "messages": {"$sum": 1}}},
                {"$sort": {"messages": -1}},
            ]
        ).to_list(length=50)
        role_session_raw = await interactions.aggregate(
            [
                {"$match": {"created_at": range_query, "$and": [tenant_match]}},
                {"$group": {"_id": "$role_view", "sessions": {"$sum": 1}}},
            ]
        ).to_list(length=50)
        role_session_map = {
            str(item.get("_id") or "unknown"): int(item.get("sessions") or 0)
            for item in role_session_raw
        }
        by_role_view = [
            {
                "roleView": str(item.get("_id") or "unknown"),
                "sessions": role_session_map.get(str(item.get("_id") or "unknown"), 0),
                "messages": int(item.get("messages") or 0),
            }
            for item in by_role_raw
        ]
        by_actor_raw = await messages.aggregate(
            [
                {"$match": user_query},
                {"$group": {"_id": "$username", "messages": {"$sum": 1}}},
                {"$sort": {"messages": -1}},
                {"$limit": 10},
            ]
        ).to_list(length=10)
        by_actor = [
            {
                "actorUserId": str(item.get("_id") or "unknown"),
                "messages": int(item.get("messages") or 0),
            }
            for item in by_actor_raw
        ]
        daily_raw = await messages.aggregate(
            [
                {"$match": base_query},
                {
                    "$group": {
                        "_id": {"$dateToString": {"format": "%Y-%m-%d", "date": "$created_at"}},
                        "messages": {"$sum": 1},
                        "openAiReplies": {
                            "$sum": {
                                "$cond": [
                                    {
                                        "$and": [
                                            {"$eq": ["$role", "assistant"]},
                                            {"$eq": ["$provider", "openai"]},
                                        ]
                                    },
                                    1,
                                    0,
                                ]
                            }
                        },
                        "fallbackReplies": {
                            "$sum": {
                                "$cond": [
                                    {
                                        "$and": [
                                            {"$eq": ["$role", "assistant"]},
                                            {"$ne": ["$provider", "openai"]},
                                        ]
                                    },
                                    1,
                                    0,
                                ]
                            }
                        },
                    }
                },
                {"$sort": {"_id": 1}},
            ]
        ).to_list(length=days_normalized + 3)
        daily = [
            {
                "date": str(item.get("_id") or ""),
                "messages": int(item.get("messages") or 0),
                "openAiReplies": int(item.get("openAiReplies") or 0),
                "fallbackReplies": int(item.get("fallbackReplies") or 0),
            }
            for item in daily_raw
        ]

        return {
            "tenant_id": tenant_db_name,
            "tenantKey": tenant_db_name,
            "days": days_normalized,
            "since": since,
            "from": _iso(since),
            "to": _iso(now),
            "total_messages": total_messages,
            "assistant_messages": assistant_messages,
            "user_messages": user_messages,
            "openai_replies": openai_replies,
            "fallback_replies": fallback_replies,
            "sessions": sessions_count,
            "top_users": top_users,
            "totals": {
                "sessions": sessions_count,
                "messages": total_messages,
                "userMessages": user_messages,
                "assistantMessages": assistant_messages,
                "openAiReplies": openai_replies,
                "fallbackReplies": fallback_replies,
            },
            "byRoleView": by_role_view,
            "byActor": by_actor,
            "daily": daily,
        }


_kalpbodh_service: KalpBodhService | None = None


def get_kalpbodh_service() -> KalpBodhService:
    global _kalpbodh_service
    if _kalpbodh_service is None:
        _kalpbodh_service = KalpBodhService()
    return _kalpbodh_service
