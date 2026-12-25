from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pymongo import ASCENDING, DESCENDING


TEMPLATES = "template_library_assets"
REVISIONS = "template_library_revisions"
USE_INTENTS = "template_library_use_intents"


def ensure_template_library_indexes(database: Any) -> None:
    database[TEMPLATES].create_index(
        [("authorityScope", ASCENDING), ("tenantId", ASCENDING), ("key", ASCENDING)],
        unique=True,
        name="uq_template_library_authority_key",
    )
    database[TEMPLATES].create_index(
        [("artifactType", ASCENDING), ("category", ASCENDING), ("updatedAt", DESCENDING)],
        name="ix_template_library_facets",
    )
    database[REVISIONS].create_index(
        [("templateId", ASCENDING), ("version", ASCENDING)],
        unique=True,
        name="uq_template_library_revision_version",
    )
    database[REVISIONS].create_index(
        [("templateId", ASCENDING), ("createdAt", DESCENDING)],
        name="ix_template_library_revisions",
    )
    database[USE_INTENTS].create_index(
        [("tenantId", ASCENDING), ("createdAt", DESCENDING)],
        name="ix_template_library_use_intents",
    )


def utc_now() -> datetime:
    return datetime.now(UTC)

