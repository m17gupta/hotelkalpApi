from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

from app.services.errors import ConflictError
from app.services.kcp_canonical import canonical_json


CONTROL_COLLECTIONS = {
    "component_definition": "kcp_component_definitions",
    "component_release_set": "kcp_component_release_sets",
    "runtime_release_manifest": "kcp_runtime_release_manifests",
    "binding_definition": "kcp_binding_definitions",
    "preset": "kcp_presets",
    "token_set": "kcp_token_sets",
}

TENANT_COLLECTIONS = {
    "page_revision": "site_page_revisions",
    "global_region_revision": "site_global_region_revisions",
    "site_release_manifest": "site_release_manifests",
    "preset": "kcp_presets",
    "preset_snapshot": "kcp_preset_snapshots",
    "token_set": "studio_theme_revisions",
}
PUBLIC_POINTER_COLLECTION = "site_release_pointers"


@dataclass(frozen=True)
class ImmutableWriteResult:
    payload: dict[str, Any]
    deduplicated: bool


class ImmutableKcpRepository:
    """Append-only KCP record storage with explicit scope metadata.

    The persisted envelope is internal storage metadata. ``payload`` remains
    the exact approved KCP contract and is the only value returned to callers.
    """

    def __init__(
        self,
        database: Any,
        *,
        collection_name: str,
        record_type: str,
        id_field: str,
        checksum_field: str = "checksum",
        tenant_id: str | None = None,
    ):
        self.collection = database[collection_name]
        self.record_type = record_type
        self.id_field = id_field
        self.checksum_field = checksum_field
        self.tenant_id = tenant_id

    def _identity(self, record_id: str) -> dict[str, Any]:
        return {
            "recordType": self.record_type,
            "recordId": record_id,
            "tenantId": self.tenant_id,
        }

    def get(self, record_id: str) -> dict[str, Any] | None:
        row = self.collection.find_one(self._identity(record_id))
        if not row:
            return None
        payload = row.get("payload")
        return deepcopy(payload) if isinstance(payload, dict) else None

    def list(self, *, limit: int = 500) -> list[dict[str, Any]]:
        query = {
            "recordType": self.record_type,
            "tenantId": self.tenant_id,
        }
        rows = (
            self.collection.find(query)
            .sort("createdAt", 1)
            .limit(max(1, min(limit, 1000)))
        )
        return [
            deepcopy(row["payload"])
            for row in rows
            if isinstance(row.get("payload"), dict)
        ]

    def list_with_metadata(self, *, limit: int = 500) -> list[dict[str, Any]]:
        query = {
            "recordType": self.record_type,
            "tenantId": self.tenant_id,
        }
        rows = (
            self.collection.find(query)
            .sort("createdAt", 1)
            .limit(max(1, min(limit, 1000)))
        )
        return [
            {
                "payload": deepcopy(row["payload"]),
                "createdAt": row.get("createdAt"),
            }
            for row in rows
            if isinstance(row.get("payload"), dict)
        ]

    def create(
        self,
        value: BaseModel | dict[str, Any],
        *,
        record_id: str | None = None,
    ) -> ImmutableWriteResult:
        payload = (
            value.model_dump(mode="json", exclude_none=False)
            if isinstance(value, BaseModel)
            else deepcopy(value)
        )
        record_id = record_id or str(payload[self.id_field])
        checksum = str(payload[self.checksum_field])
        serialized = canonical_json(payload)
        identity = self._identity(record_id)
        existing = self.collection.find_one(identity)
        if existing:
            if (
                existing.get("canonicalJson") == serialized
                and existing.get("checksum") == checksum
            ):
                return ImmutableWriteResult(
                    payload=deepcopy(existing["payload"]),
                    deduplicated=True,
                )
            raise ConflictError(
                f"{self.record_type} '{record_id}' is immutable and already exists "
                "with different content."
            )

        envelope = {
            **identity,
            "checksum": checksum,
            "canonicalJson": serialized,
            "payload": deepcopy(payload),
            "createdAt": datetime.now(UTC),
        }
        try:
            self.collection.insert_one(envelope)
        except DuplicateKeyError as exc:
            concurrent = self.collection.find_one(identity)
            if (
                concurrent
                and concurrent.get("canonicalJson") == serialized
                and concurrent.get("checksum") == checksum
            ):
                return ImmutableWriteResult(
                    payload=deepcopy(concurrent["payload"]),
                    deduplicated=True,
                )
            raise ConflictError(
                f"{self.record_type} '{record_id}' was concurrently created "
                "with different content."
            ) from exc
        return ImmutableWriteResult(payload=deepcopy(payload), deduplicated=False)

    def latest(
        self,
        *,
        site_id: str,
        secondary_field: str | None = None,
        secondary_value: str | None = None,
    ) -> dict[str, Any] | None:
        query = {
            "recordType": self.record_type,
            "tenantId": self.tenant_id,
            "payload.siteId": site_id,
        }
        if secondary_field and secondary_value is not None:
            query[f"payload.{secondary_field}"] = secondary_value
        rows = list(self.collection.find(query).sort("createdAt", -1).limit(1))
        if not rows:
            return None
        payload = rows[0].get("payload")
        return deepcopy(payload) if isinstance(payload, dict) else None


def ensure_kcp_control_indexes(database: Any) -> None:
    for collection_name in CONTROL_COLLECTIONS.values():
        database[collection_name].create_index(
            [("recordType", 1), ("recordId", 1)],
            unique=True,
            name="uq_kcp_control_record",
        )
        database[collection_name].create_index(
            [("checksum", 1)],
            name="ix_kcp_control_checksum",
        )


def ensure_kcp_tenant_indexes(database: Any) -> None:
    for collection_name in TENANT_COLLECTIONS.values():
        database[collection_name].create_index(
            [("tenantId", 1), ("recordType", 1), ("recordId", 1)],
            unique=True,
            name="uq_kcp_tenant_record",
            partialFilterExpression={
                "tenantId": {"$exists": True},
                "recordType": {"$exists": True},
                "recordId": {"$exists": True},
            },
        )
        database[collection_name].create_index(
            [("tenantId", 1), ("checksum", 1)],
            name="ix_kcp_tenant_checksum",
        )
    database[TENANT_COLLECTIONS["page_revision"]].create_index(
        [
            ("tenantId", 1),
            ("recordType", 1),
            ("payload.siteId", 1),
            ("payload.pageKey", 1),
            ("createdAt", -1),
        ],
        name="ix_kcp_page_revision_sequence",
    )
    database[TENANT_COLLECTIONS["site_release_manifest"]].create_index(
        [
            ("tenantId", 1),
            ("recordType", 1),
            ("payload.siteId", 1),
            ("createdAt", -1),
        ],
        name="ix_kcp_site_release_sequence",
    )
    database[PUBLIC_POINTER_COLLECTION].create_index(
        [("tenantId", 1), ("siteId", 1)],
        unique=True,
        name="uq_kcp_public_site_pointer",
    )
