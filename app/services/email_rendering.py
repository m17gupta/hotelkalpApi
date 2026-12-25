from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any


PLACEHOLDER = re.compile(r"{{\s*([A-Za-z][A-Za-z0-9_.]{0,119})\s*}}")
UNSAFE_TEMPLATE_SYNTAX = re.compile(r"{{{|}}}|{%|{#")
MAX_SUBJECT = 998
MAX_TEXT_BYTES = 256 * 1024
MAX_HTML_BYTES = 512 * 1024


@dataclass(frozen=True)
class RenderedEmail:
    subject: str
    text: str | None
    html: str | None


def _lookup(context: dict[str, Any], path: str) -> Any:
    value: Any = context
    for segment in path.split("."):
        if not isinstance(value, dict) or segment not in value:
            raise ValueError(f"Email template variable is missing: {path}")
        value = value[segment]
    if value is None:
        return ""
    if not isinstance(value, (str, int, float, bool)):
        raise ValueError(f"Email template variable must be scalar: {path}")
    return value


def _render(source: str, context: dict[str, Any], *, escape_html: bool) -> str:
    if UNSAFE_TEMPLATE_SYNTAX.search(source):
        raise ValueError("Email template contains unsupported executable or unescaped syntax")

    def replace(match: re.Match[str]) -> str:
        value = str(_lookup(context, match.group(1)))
        return html.escape(value, quote=True) if escape_html else value

    rendered = PLACEHOLDER.sub(replace, source)
    if "{{" in rendered or "}}" in rendered:
        raise ValueError("Email template contains malformed placeholder syntax")
    return rendered


def render_approved_email_payload(payload: dict[str, Any], context: dict[str, Any]) -> RenderedEmail:
    """Render inert approved-template fields without evaluation or secret access."""
    subject_source = payload.get("subject")
    text_source = payload.get("text")
    html_source = payload.get("html")
    if not isinstance(subject_source, str) or not subject_source.strip():
        raise ValueError("Approved email template requires a subject")
    if not any(isinstance(value, str) and value.strip() for value in (text_source, html_source)):
        raise ValueError("Approved email template requires text or HTML content")
    subject = _render(subject_source, context, escape_html=True).strip()
    if "\r" in subject or "\n" in subject or not subject or len(subject) > MAX_SUBJECT:
        raise ValueError("Rendered email subject is invalid")
    text = _render(text_source, context, escape_html=False) if isinstance(text_source, str) else None
    rendered_html = _render(html_source, context, escape_html=True) if isinstance(html_source, str) else None
    if text is not None and len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ValueError("Rendered email text exceeds the governed size limit")
    if rendered_html is not None and len(rendered_html.encode("utf-8")) > MAX_HTML_BYTES:
        raise ValueError("Rendered email HTML exceeds the governed size limit")
    return RenderedEmail(subject=subject, text=text, html=rendered_html)
