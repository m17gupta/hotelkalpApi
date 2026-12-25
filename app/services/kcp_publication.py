from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from pymongo.errors import DuplicateKeyError

from app.repositories.kcp import PUBLIC_POINTER_COLLECTION
from app.schemas.kcp import PageRevision, SiteReleaseManifest
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.kcp_persistence import KcpPersistenceService


class KcpPublicationService:
    """Own the mutable public content pointer; never select or deploy runtimes."""

    def __init__(self, persistence: KcpPersistenceService):
        self.persistence = persistence
        self.collection = persistence.tenant_database[PUBLIC_POINTER_COLLECTION]

    def get_pointer(self, site_id: str) -> dict[str, Any] | None:
        row = self.collection.find_one(
            {"tenantId": self.persistence.tenant_id, "siteId": site_id},
            {"_id": 0},
        )
        return deepcopy(row) if row else None

    def _release(self, release_id: str, checksum: str) -> SiteReleaseManifest:
        release = self.persistence.get_site_release(release_id)
        if release is None:
            raise NotFoundError(
                f"SiteReleaseManifest '{release_id}' is not persisted."
            )
        if release.siteChecksum != checksum:
            raise ConflictError("The site release checksum is stale.")
        for route, pointer in release.routes.items():
            page = self.persistence.get_page_revision(pointer.pageRevisionId)
            if page is None:
                raise NotFoundError(
                    f"Route '{route}' references a missing PageRevision."
                )
            if page.status not in {"approved", "published"}:
                raise ValidationError(
                    f"Route '{route}' references PageRevision "
                    f"'{page.pageRevisionId}' with status '{page.status}'."
                )
        return release

    def _descends_from(
        self,
        release: SiteReleaseManifest,
        ancestor_release_id: str,
    ) -> bool:
        """Follow immutable lineage without treating the latest record as public."""

        parent_id = release.parentSiteReleaseId
        visited = {release.siteReleaseId}
        while parent_id:
            if parent_id == ancestor_release_id:
                return True
            if parent_id in visited:
                raise ValidationError("The site-release lineage contains a cycle.")
            visited.add(parent_id)
            parent = self.persistence.get_site_release(parent_id)
            if parent is None:
                raise NotFoundError(
                    f"SiteReleaseManifest lineage parent '{parent_id}' is missing."
                )
            if parent.siteId != release.siteId:
                raise ValidationError(
                    "The site-release lineage crosses a site boundary."
                )
            parent_id = parent.parentSiteReleaseId
        return False

    @staticmethod
    def _response(row: dict[str, Any]) -> dict[str, Any]:
        return {key: deepcopy(value) for key, value in row.items() if key != "_id"}

    def promote(
        self,
        *,
        release_id: str,
        checksum: str,
        expected_version: int,
        actor_id: str,
        reason: str,
        operation_key: str,
    ) -> tuple[dict[str, Any], bool]:
        release = self._release(release_id, checksum)
        identity = {
            "tenantId": self.persistence.tenant_id,
            "siteId": release.siteId,
        }
        current = self.collection.find_one(identity)
        if current and current.get("lastOperationKey") == operation_key:
            return self._response(current), True
        if current is None:
            if expected_version != 0:
                raise ConflictError("The public release pointer version is stale.")
            row = {
                **identity,
                "activeSiteReleaseId": release.siteReleaseId,
                "activeSiteChecksum": release.siteChecksum,
                "previousSiteReleaseId": None,
                "previousSiteChecksum": None,
                "version": 1,
                "promotedAt": datetime.now(UTC).isoformat(),
                "promotedBy": actor_id,
                "reason": reason,
                "lastOperationKey": operation_key,
            }
            try:
                self.collection.insert_one(row)
            except DuplicateKeyError as exc:
                raise ConflictError(
                    "The public release pointer was concurrently created."
                ) from exc
            return self._response(row), False

        if int(current.get("version") or 0) != expected_version:
            raise ConflictError("The public release pointer version is stale.")
        if not self._descends_from(
            release,
            str(current.get("activeSiteReleaseId")),
        ):
            raise ConflictError(
                "The candidate does not descend from the active public release."
            )
        row = {
            **identity,
            "activeSiteReleaseId": release.siteReleaseId,
            "activeSiteChecksum": release.siteChecksum,
            "previousSiteReleaseId": current.get("activeSiteReleaseId"),
            "previousSiteChecksum": current.get("activeSiteChecksum"),
            "version": expected_version + 1,
            "promotedAt": datetime.now(UTC).isoformat(),
            "promotedBy": actor_id,
            "reason": reason,
            "lastOperationKey": operation_key,
        }
        result = self.collection.update_one(
            {"_id": current["_id"], "version": expected_version},
            {"$set": row},
        )
        if result.matched_count != 1:
            raise ConflictError("The public release pointer changed concurrently.")
        updated = self.collection.find_one({"_id": current["_id"]})
        return self._response(updated or row), False

    def rollback(
        self,
        *,
        site_id: str,
        target_release_id: str,
        target_checksum: str,
        expected_active_release_id: str,
        expected_active_checksum: str,
        expected_version: int,
        actor_id: str,
        reason: str,
        operation_key: str,
    ) -> tuple[dict[str, Any], bool]:
        target = self._release(target_release_id, target_checksum)
        if target.siteId != site_id:
            raise ValidationError("Rollback target belongs to another site.")
        identity = {
            "tenantId": self.persistence.tenant_id,
            "siteId": site_id,
        }
        current = self.collection.find_one(identity)
        if current is None:
            raise NotFoundError("No public release pointer exists for this site.")
        if current.get("lastOperationKey") == operation_key:
            return self._response(current), True
        if (
            int(current.get("version") or 0) != expected_version
            or current.get("activeSiteReleaseId") != expected_active_release_id
            or current.get("activeSiteChecksum") != expected_active_checksum
        ):
            raise ConflictError("The active public release pointer is stale.")
        if (
            current.get("previousSiteReleaseId") != target_release_id
            or current.get("previousSiteChecksum") != target_checksum
        ):
            raise ValidationError(
                "Rollback is limited to the exact previous public release."
            )
        row = {
            **identity,
            "activeSiteReleaseId": target.siteReleaseId,
            "activeSiteChecksum": target.siteChecksum,
            "previousSiteReleaseId": current.get("activeSiteReleaseId"),
            "previousSiteChecksum": current.get("activeSiteChecksum"),
            "version": expected_version + 1,
            "promotedAt": datetime.now(UTC).isoformat(),
            "promotedBy": actor_id,
            "reason": reason,
            "lastOperationKey": operation_key,
        }
        result = self.collection.update_one(
            {
                "_id": current["_id"],
                "version": expected_version,
                "activeSiteReleaseId": expected_active_release_id,
                "activeSiteChecksum": expected_active_checksum,
            },
            {"$set": row},
        )
        if result.matched_count != 1:
            raise ConflictError("The public release pointer changed concurrently.")
        updated = self.collection.find_one({"_id": current["_id"]})
        return self._response(updated or row), False

    def active_page(self, *, site_id: str, route: str) -> PageRevision | None:
        pointer = self.get_pointer(site_id)
        if pointer is None:
            return None
        release = self._release(
            str(pointer["activeSiteReleaseId"]),
            str(pointer["activeSiteChecksum"]),
        )
        route_pointer = release.routes.get(route)
        if route_pointer is None:
            return None
        return self.persistence.get_page_revision(route_pointer.pageRevisionId)
