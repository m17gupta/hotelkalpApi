from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime, timezone

_SCRIPT_RE = re.compile(r"<script[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL)
_STYLE_RE = re.compile(r"<style[^>]*>.*?</style>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_SECRET_PATTERNS = (
    re.compile(r"sk-proj-[A-Za-z0-9_-]{10,}", re.IGNORECASE),
    re.compile(r"sk-[A-Za-z0-9_-]{10,}", re.IGNORECASE),
    re.compile(r"github_pat_[A-Za-z0-9_]{10,}", re.IGNORECASE),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{10,}", re.IGNORECASE),
)
_BEARER_RE = re.compile(r"Bearer\s+([A-Za-z0-9._-]{10,})", re.IGNORECASE)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _compact_text(value: str, *, max_len: int = 140) -> str:
    text = " ".join((value or "").strip().split())
    if len(text) <= max_len:
        return text
    return f"{text[: max_len - 3]}..."


def _hash_seed(*parts: str) -> int:
    raw = "|".join(parts).encode("utf-8")
    digest = hashlib.sha1(raw).hexdigest()
    return int(digest[:10], 16)


def _sanitize_segment(value: str, fallback: str) -> str:
    raw = re.sub(r"[^a-zA-Z0-9._-]+", "_", (value or "").strip())
    raw = raw.strip("._")
    return raw or fallback


def _collapse_text(value: str) -> str:
    lines = [line.strip() for line in str(value or "").splitlines()]
    compact = "\n".join(line for line in lines if line)
    return compact.strip()


def _mask_secret(secret: str) -> str:
    token = str(secret or "").strip()
    if not token:
        return "***"
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-4:]}"


def _sanitize_error_text(value: str, *, max_len: int = 900) -> str:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return "Unknown error"

    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: _mask_secret(m.group(0)), text)
    text = _BEARER_RE.sub(lambda m: f"Bearer {_mask_secret(m.group(1))}", text)

    lowered = text.lower()
    if "incorrect api key provided" in lowered or "invalid_api_key" in lowered:
        return (
            "OpenAI authentication failed. Verify OPENAI_API_KEY in backend runtime and restart backend service "
            "(pm2 restart kalptree-db-backend --update-env)."
        )
    if "no api key provided" in lowered and "openai" in lowered:
        return (
            "OpenAI API key is missing in backend runtime. Set OPENAI_API_KEY and restart backend service "
            "(pm2 restart kalptree-db-backend --update-env)."
        )

    if len(text) <= max_len:
        return text
    return f"{text[: max_len - 3]}..."


def _strip_html_to_text(raw_html: str) -> str:
    source = str(raw_html or "")
    source = _SCRIPT_RE.sub(" ", source)
    source = _STYLE_RE.sub(" ", source)
    source = _TAG_RE.sub(" ", source)
    source = html.unescape(source)
    source = re.sub(r"[ \t]+", " ", source)
    source = re.sub(r"\n{3,}", "\n\n", source)
    return _collapse_text(source)
