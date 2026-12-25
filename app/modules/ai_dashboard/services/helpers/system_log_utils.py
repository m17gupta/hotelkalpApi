from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode


def _as_str(value: Any) -> str:
    return str(value or "").strip()


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    raw = _as_str(value)
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed
    except Exception:
        return None


def _iso(value: Any) -> str:
    parsed = _parse_dt(value)
    if parsed is None:
        return datetime.now(timezone.utc).isoformat()
    return parsed.astimezone(timezone.utc).isoformat()


def _module_from_path(path: str) -> str:
    raw = _as_str(path).lower()
    parts = [p for p in raw.split("/") if p]
    if not parts:
        return "system"
    if parts[0] == "api":
        if len(parts) >= 3 and parts[1] == "workflows":
            return parts[2]
        if len(parts) >= 2:
            return parts[1]
        return "api"
    if parts[0] in {"v1", "v2"}:
        return parts[1] if len(parts) > 1 else parts[0]
    return parts[0]


def _module_from_action(action: str) -> str:
    raw = _as_str(action).lower()
    if not raw:
        return "system"
    if "/" in raw:
        return _module_from_path(raw)
    if "." in raw:
        return raw.split(".", 1)[0]
    return raw


def _status_from_code(status_code: int) -> str:
    if status_code >= 500:
        return "failed"
    if status_code >= 400:
        return "failed"
    return "success"


def _severity_for_status(status: str) -> str:
    if status == "failed":
        return "error"
    if status == "running":
        return "warning"
    return "info"


def _matches_q(item: dict[str, Any], q: str) -> bool:
    if not q:
        return True
    needle = q.lower()
    haystack = " ".join(
        [
            _as_str(item.get("source")),
            _as_str(item.get("module")),
            _as_str(item.get("status")),
            _as_str(item.get("actor")),
            _as_str(item.get("role")),
            _as_str(item.get("tenant_id")),
            _as_str(item.get("action")),
            _as_str(item.get("message")),
            _as_str(item.get("path")),
            _as_str(item.get("method")),
        ]
    ).lower()
    return needle in haystack


def _regex_contains(value: str) -> dict[str, str]:
    return {"$regex": value, "$options": "i"}


def _mask_text(value: str, *, prefix: int = 4, suffix: int = 3) -> str:
    token = _as_str(value)
    if not token:
        return ""
    if len(token) <= prefix + suffix:
        return "*" * len(token)
    return f"{token[:prefix]}***{token[-suffix:]}"


def _sanitize_query(value: Any) -> str:
    raw = _as_str(value)
    if not raw:
        return ""
    sensitive_parts = ("token", "secret", "password", "authorization", "auth", "api_key", "key")
    try:
        pairs = parse_qsl(raw, keep_blank_values=True)
        if not pairs:
            return raw[:800]
        safe_pairs: list[tuple[str, str]] = []
        for key, item in pairs:
            key_norm = _as_str(key).lower()
            item_value = _as_str(item)
            if any(part in key_norm for part in sensitive_parts):
                safe_pairs.append((key, _mask_text(item_value)))
            elif len(item_value) > 160:
                safe_pairs.append((key, f"{item_value[:80]}...{item_value[-20:]}"))
            else:
                safe_pairs.append((key, item_value))
        return urlencode(safe_pairs, doseq=True)[:800]
    except Exception:
        return raw[:800]
