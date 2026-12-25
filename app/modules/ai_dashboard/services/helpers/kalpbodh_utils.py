from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _session_title_from_text(text: str) -> str:
    clean = " ".join(str(text or "").strip().split())
    if not clean:
        return "New KalpBodh Session"
    if len(clean) <= 60:
        return clean
    return clean[:57].rstrip() + "..."


def _iso(dt: datetime | None) -> str:
    if not dt:
        return ""
    return dt.astimezone(timezone.utc).isoformat()


def _add_days(dt: datetime, days: int) -> datetime:
    return dt + timedelta(days=max(1, int(days)))


def _as_utc(dt: datetime | None) -> datetime | None:
    if not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _slug_token(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")


def _extract_email(value: str) -> str | None:
    match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", str(value or ""))
    if not match:
        return None
    return str(match.group(0)).strip().lower()


def _extract_decimal(value: str) -> float | None:
    match = re.search(r"(?:₹|rs\.?|inr|\$)?\s*([0-9]+(?:\.[0-9]+)?)", str(value or ""), flags=re.IGNORECASE)
    if not match:
        return None
    try:
        return float(match.group(1))
    except Exception:
        return None
