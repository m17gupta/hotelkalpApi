from __future__ import annotations

import re
from typing import Any


def suggestion_chips(route_context: str) -> list[str]:
    route = str(route_context or "").lower()
    if route.startswith("/orchestrator"):
        return [
            "Validate my workflow graph",
            "Find execution bottlenecks",
            "Give a safer retry strategy",
        ]
    if route.startswith("/ai-training"):
        return [
            "Why is training not progressing?",
            "How do I map sources to agents?",
            "How do I reset agent memory safely?",
        ]
    if route.startswith("/workspace") and route.endswith("/website"):
        return [
            "How do I verify generated website quality?",
            "Should I publish or rollback?",
            "Give a release checklist",
        ]
    if route.startswith("/dashboard"):
        return [
            "How do I inspect schema relationships?",
            "What collections look orphaned?",
            "Give DB quality checks",
        ]
    return [
        "Show products top 10",
        "Show pending orders",
        "Create product name: Sample Tee sku: SAMP-TEE-01 price: 999",
    ]


def field_value(message: str, keys: list[str]) -> str | None:
    text = str(message or "")
    for key in keys:
        pattern = rf"\b{re.escape(key)}\b\s*[:=]\s*(.+?)(?=\s+\b[a-zA-Z_]+\b\s*[:=]|[,;\n]|$)"
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            value = str(match.group(1) or "").strip().strip('"').strip("'")
            if value:
                return value
    return None


def extract_limit(message: str, default: int = 8, min_value: int = 1, max_value: int = 20) -> int:
    text = str(message or "")
    match = re.search(r"\b(top|first|last|limit)\s+([0-9]{1,3})\b", text, flags=re.IGNORECASE)
    if not match:
        return max(min_value, min(default, max_value))
    try:
        value = int(match.group(2))
    except Exception:
        value = default
    return max(min_value, min(value, max_value))


def extract_status(message: str, allowed: list[str]) -> str | None:
    text = str(message or "").lower()
    for status in allowed:
        if re.search(rf"\b{re.escape(status)}\b", text):
            return status
    return None


def parse_product_name(message: str) -> str | None:
    text = str(message or "").strip()
    if not text:
        return None
    explicit = field_value(text, ["name", "product_name", "product"])
    if explicit:
        return explicit
    quoted = re.search(r"(?:called|named)\s+['\"]([^'\"]+)['\"]", text, flags=re.IGNORECASE)
    if quoted:
        return str(quoted.group(1)).strip()
    called = re.search(r"(?:called|named)\s+([^,.;\n]+)", text, flags=re.IGNORECASE)
    if called:
        return str(called.group(1)).strip()
    command_tail = re.sub(r"^\s*(create|add|new)\s+(a\s+)?product\s*", "", text, flags=re.IGNORECASE)
    command_tail = re.split(
        r"\b(price|sku|category|status|description|desc)\b",
        command_tail,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    command_tail = command_tail.strip(" ,.;")
    return command_tail or None


def parse_category_name(message: str) -> str | None:
    text = str(message or "").strip()
    explicit = field_value(text, ["name", "category", "category_name"])
    if explicit:
        return explicit
    quoted = re.search(r"(?:called|named)\s+['\"]([^'\"]+)['\"]", text, flags=re.IGNORECASE)
    if quoted:
        return str(quoted.group(1)).strip()
    command_tail = re.sub(r"^\s*(create|add|new)\s+(a\s+)?category\s*", "", text, flags=re.IGNORECASE)
    command_tail = re.split(r"\b(type|status|description|desc)\b", command_tail, maxsplit=1, flags=re.IGNORECASE)[0]
    command_tail = command_tail.strip(" ,.;")
    return command_tail or None


def parse_order_customer_name(message: str) -> str | None:
    text = str(message or "").strip()
    explicit = field_value(text, ["customer", "customer_name", "name"])
    if explicit:
        return explicit
    named = re.search(r"\bfor\s+([A-Za-z][A-Za-z0-9 _.-]{2,60})", text, flags=re.IGNORECASE)
    if named:
        value = str(named.group(1)).strip()
        value = re.split(r"\b(email|total|amount|status|order)\b", value, maxsplit=1, flags=re.IGNORECASE)[0].strip()
        return value or None
    return None


def product_preview(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row.get("_id") or ""),
        "name": str(row.get("name") or ""),
        "sku": str(row.get("sku") or ""),
        "status": str(row.get("status") or ""),
        "price": float(row.get("price") or 0),
        "stock": int(row.get("totalStock") or 0),
    }


def order_preview(row: dict[str, Any]) -> dict[str, Any]:
    customer = row.get("customer") if isinstance(row.get("customer"), dict) else {}
    return {
        "id": str(row.get("_id") or ""),
        "orderNumber": str(row.get("orderNumber") or ""),
        "status": str(row.get("status") or ""),
        "paymentStatus": str(row.get("paymentStatus") or ""),
        "total": float(row.get("total") or 0),
        "customerName": str(customer.get("name") or ""),
        "customerEmail": str(customer.get("email") or ""),
    }


def category_preview(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row.get("_id") or ""),
        "name": str(row.get("name") or ""),
        "slug": str(row.get("slug") or ""),
        "type": str(row.get("type") or ""),
        "status": str(row.get("status") or ""),
        "entityCount": int(row.get("entityCount") or 0),
    }


def extract_product_reference(message: str) -> str | None:
    text = str(message or "")
    ref = field_value(text, ["product_id", "productid", "id", "sku", "name", "product"])
    if ref:
        return ref
    sku_match = re.search(r"\bsku\b\s*[:=]\s*([A-Za-z0-9._-]{2,80})", text, flags=re.IGNORECASE)
    if sku_match:
        return str(sku_match.group(1)).strip()
    called = re.search(r"\bproduct\b\s+(?:called|named)\s+['\"]?([^,'\";\n]+)", text, flags=re.IGNORECASE)
    if called:
        return str(called.group(1)).strip()
    trailing = re.sub(r"^\s*(delete|remove)\s+(the\s+)?product\s*", "", text, flags=re.IGNORECASE).strip(" ,.;")
    trailing = re.split(r"\b(confirm|please|now)\b", trailing, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    return trailing or None


def extract_category_reference(message: str) -> str | None:
    text = str(message or "")
    ref = field_value(text, ["category_id", "categoryid", "id", "slug", "name", "category"])
    if ref:
        return ref
    slug_match = re.search(r"\bslug\b\s*[:=]\s*([A-Za-z0-9._-]{2,80})", text, flags=re.IGNORECASE)
    if slug_match:
        return str(slug_match.group(1)).strip()
    called = re.search(r"\bcategory\b\s+(?:called|named)\s+['\"]?([^,'\";\n]+)", text, flags=re.IGNORECASE)
    if called:
        return str(called.group(1)).strip()
    trailing = re.sub(r"^\s*(delete|remove)\s+(the\s+)?category\s*", "", text, flags=re.IGNORECASE).strip(" ,.;")
    trailing = re.split(r"\b(confirm|please|now)\b", trailing, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    return trailing or None


def extract_order_reference(message: str) -> str | None:
    text = str(message or "")
    ref = field_value(text, ["order_id", "orderid", "order_number", "ordernumber", "order", "id"])
    if ref:
        return ref
    order_match = re.search(r"\border\s*(?:#|number|id)?\s*[:=]?\s*([A-Za-z0-9_-]{4,80})", text, flags=re.IGNORECASE)
    if order_match:
        return str(order_match.group(1)).strip()
    trailing = re.sub(r"^\s*(delete|remove|update|set|mark)\s+(the\s+)?order\s*", "", text, flags=re.IGNORECASE).strip(" ,.;")
    trailing = re.split(r"\b(as|status|to|confirm|please|now)\b", trailing, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    return trailing or None


def is_confirm_message(message: str) -> bool:
    text = str(message or "").strip().lower()
    return bool(
        text in {"confirm", "yes", "y", "proceed", "do it", "okay confirm", "ok confirm"}
        or text.startswith("confirm ")
        or text.startswith("yes ")
    )


def is_cancel_message(message: str) -> bool:
    text = str(message or "").strip().lower()
    return bool(
        text in {"cancel", "abort", "stop", "no", "skip"}
        or text.startswith("cancel ")
        or text.startswith("abort ")
    )


def terminal_command_response(command: str, tenant_db_name: str) -> tuple[str, list[str]]:
    cmd = command.strip().lower()
    if cmd in {"/help", "/?"}:
        return (
            (
                "AI Terminal commands: /help, /status, /routes, /training, /website, /db. "
                "You can also type plain natural language prompts."
            ),
            ["/status", "/routes", "/training"],
        )
    if cmd == "/status":
        return (
            f"Terminal online. Active DB context: {tenant_db_name}. Provider mode: fallback-rules.",
            ["/routes", "/db", "/training"],
        )
    if cmd == "/routes":
        return (
            "Core routes: /home, /orchestrator, /ai-training, /kalpbodh, /terminal, /admin/businesses, /admin/registry.",
            ["/training", "/website", "/db"],
        )
    if cmd == "/training":
        return (
            "Training flow: add source -> map agents -> sync source -> verify chunks/docs -> run retrieval QA.",
            ["Open /ai-training", "Run source sync", "Inspect indexed documents"],
        )
    if cmd == "/website":
        return (
            "Website flow: generate build -> review QA -> publish staging -> publish production -> monitor deployment history.",
            ["Open workspace website", "Review QA", "Publish staging"],
        )
    if cmd == "/db":
        return (
            "Database flow: inspect graph -> check orphan collections -> validate indexes -> sample documents.",
            ["Open /dashboard", "Run auto layout", "Inspect indexes"],
        )
    return (
        f"Unknown command '{command}'. Run /help for available commands.",
        ["/help"],
    )
