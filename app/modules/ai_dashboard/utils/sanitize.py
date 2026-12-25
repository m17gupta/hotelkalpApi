from __future__ import annotations

import re

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def sanitize_search_input(value: str | None, *, max_len: int = 120) -> str:
    raw = str(value or "")
    raw = _CONTROL_CHARS.sub("", raw)
    raw = raw.strip()
    return raw[:max_len]

