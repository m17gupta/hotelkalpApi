from __future__ import annotations

from typing import Any
from app.services.email_fixed_templates import FIXED_EMAIL_PAYLOADS, fixed_email_revision
from app.services.email_rendering import render_approved_email_payload


FIXED_DEFAULT_TEMPLATES: dict[str, dict[str, str]] = {
    key: {"subject": payload["subject"], "heading": payload["heading"]}
    for key, payload in FIXED_EMAIL_PAYLOADS.items()
}


def render_fixed_template(
    template_key: str,
    values: dict[str, Any],
    *,
    business_name: str,
) -> tuple[str, str, str]:
    revision = fixed_email_revision(f"fixed:{template_key}", f"fixed:{template_key}:v1")
    if revision is None:
        raise ValueError(f"Default email template is not approved: {template_key}")
    context = {
        "formName": values.get("form_name") or values.get("formName") or "Form",
        "orderNumber": values.get("order_number") or values.get("orderNumber") or "",
        "businessName": values.get("business_name") or values.get("businessName") or business_name or "Your business",
        "itemName": values.get("item_name") or values.get("itemName") or "Work item",
    }
    rendered = render_approved_email_payload(revision["payload"], context)
    return rendered.subject, rendered.html or "", rendered.text or ""
