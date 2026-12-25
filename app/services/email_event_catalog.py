from __future__ import annotations


EMAIL_EVENT_CATALOG: dict[str, dict] = {
    "form.submitted": {
        "domain": "business", "availability": "implemented", "priority": "transactional",
        "audiences": {"business_member", "explicit_internal"},
        "conditionFields": {"formId", "workflow.type", "workflow.status"},
        "platformFallbackTemplate": "business.form.submitted",
    },
    "commerce.order.created": {
        "domain": "commerce", "availability": "implemented", "priority": "transactional",
        "audiences": {"customer", "business_member"},
        "conditionFields": {"status", "total_minor"},
        "platformFallbackTemplate": "commerce.order.confirmed",
    },
    "user.created": {
        "domain": "security", "availability": "implemented", "priority": "transactional",
        "audiences": {"event_actor"}, "conditionFields": set(),
        "platformFallbackTemplate": "security.user.welcome",
    },
    "invoice.issued": {
        "domain": "commerce", "availability": "implemented", "priority": "transactional",
        "audiences": {"customer", "business_member"}, "conditionFields": {"status"},
        "platformFallbackTemplate": None,
    },
    "business.crm.contact.updated": {
        "domain": "business", "availability": "implemented", "priority": "internal_work",
        "audiences": {"business_member", "explicit_internal"}, "conditionFields": set(),
        "platformFallbackTemplate": None,
    },
    "travel.lead.updated": {
        "domain": "business", "availability": "implemented", "priority": "internal_work",
        "audiences": {"business_member", "explicit_internal"}, "conditionFields": {"status"},
        "platformFallbackTemplate": None,
    },
    "publishing.content.published": {
        "domain": "website", "availability": "implemented", "priority": "internal_work",
        "audiences": {"business_member", "explicit_internal"}, "conditionFields": {"page_slug", "route_path"},
        "platformFallbackTemplate": None,
    },
    "work.item.assigned": {
        "domain": "work", "availability": "implemented", "priority": "internal_work",
        "audiences": {"business_member"}, "conditionFields": {"workType", "priority"},
        "platformFallbackTemplate": "work.item.assigned",
    },
    "work.approval.requested": {
        "domain": "work", "availability": "implemented", "priority": "internal_work",
        "audiences": {"business_member"}, "conditionFields": {"approvalType", "risk"},
        "platformFallbackTemplate": "work.approval.requested",
    },
    "work.approval.decided": {
        "domain": "work", "availability": "implemented", "priority": "internal_work",
        "audiences": {"business_member", "explicit_internal"},
        "conditionFields": {"approvalType", "decision", "workType"},
        "platformFallbackTemplate": None,
    },
    "website.release.deployed": {
        "domain": "website", "availability": "implemented", "priority": "operational",
        "audiences": {"business_member", "explicit_internal"},
        "conditionFields": {"status", "releaseId"}, "platformFallbackTemplate": None,
    },
    "website.release.failed": {
        "domain": "website", "availability": "implemented", "priority": "operational",
        "audiences": {"business_member", "explicit_internal"}, "conditionFields": {"status", "releaseId"},
        "platformFallbackTemplate": None,
    },
    "website.release.rolled_back": {
        "domain": "website", "availability": "implemented", "priority": "operational",
        "audiences": {"business_member", "explicit_internal"}, "conditionFields": {"status", "releaseId"},
        "platformFallbackTemplate": None,
    },
}


def public_event_catalog() -> list[dict]:
    return [
        {"eventName": name, **{key: (sorted(value) if isinstance(value, set) else value)
                               for key, value in definition.items()}}
        for name, definition in sorted(EMAIL_EVENT_CATALOG.items())
    ]
