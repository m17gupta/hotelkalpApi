from __future__ import annotations

import hashlib
import json


FIXED_EMAIL_PAYLOADS: dict[str, dict[str, str]] = {
    "business.form.submitted": {
        "subject": "New form submission: {{formName}}",
        "heading": "A new form submission was received",
        "html": "<h1>A new form submission was received</h1><p>Open Forms in Kalp Admin to review the stored submission.</p>",
        "text": "A new form submission was received. Open Forms in Kalp Admin to review the stored submission.",
    },
    "commerce.order.confirmed": {
        "subject": "Order {{orderNumber}} confirmed",
        "heading": "Your order is confirmed",
        "html": "<h1>Your order is confirmed</h1><p>Open your business workspace to review the order.</p>",
        "text": "Your order is confirmed. Open your business workspace to review the order.",
    },
    "security.user.welcome": {
        "subject": "Welcome to {{businessName}}",
        "heading": "Your business workspace is ready",
        "html": "<h1>Your business workspace is ready</h1><p>Sign in to Kalp OS to continue.</p>",
        "text": "Your business workspace is ready. Sign in to Kalp OS to continue.",
    },
    "work.approval.requested": {
        "subject": "Approval requested: {{itemName}}",
        "heading": "Your approval is required",
        "html": "<h1>Your approval is required</h1><p>Open the governed work item before making a decision.</p>",
        "text": "Your approval is required. Open the governed work item before making a decision.",
    },
    "work.item.assigned": {
        "subject": "Work assigned: {{itemName}}",
        "heading": "A work item was assigned to you",
        "html": "<h1>A work item was assigned to you</h1><p>Open the business workspace to review it.</p>",
        "text": "A work item was assigned to you. Open the business workspace to review it.",
    },
}


def fixed_email_revision(template_id: str, revision_id: str) -> dict | None:
    prefix = "fixed:"
    if not template_id.startswith(prefix) or revision_id != f"{template_id}:v1":
        return None
    key = template_id[len(prefix):]
    payload = FIXED_EMAIL_PAYLOADS.get(key)
    if payload is None:
        return None
    checksum = "sha256:" + hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {
        "templateId": template_id, "revisionId": revision_id,
        "checksum": checksum, "key": key, "payload": dict(payload),
    }
