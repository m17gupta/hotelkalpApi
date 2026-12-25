from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import HealthObservationModel, OperationalResourceModel
from app.repositories.kcp import (
    CONTROL_COLLECTIONS,
    TENANT_COLLECTIONS,
    ImmutableKcpRepository,
    ImmutableWriteResult,
)
from app.schemas.kcp import (
    BindingDefinition,
    ComponentDefinition,
    ComponentPreset,
    ComponentReleaseSet,
    GlobalRegionRevision,
    OptionPreset,
    PageRevision,
    RuntimeAvailabilityRecord,
    RuntimeReleaseManifest,
    SiteReleaseManifest,
    TokenSet,
)
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.kcp_canonical import (
    canonical_checksum,
    canonical_json,
    validate_release_set_composition,
    validate_runtime_manifest,
    validate_site_release,
    verify_document_checksum,
)


class KcpPersistenceService:
    """Inactive persistence boundary for approved KCP fixture contracts."""

    def __init__(
        self,
        control_database: Any,
        tenant_database: Any,
        *,
        tenant_id: str,
    ):
        self.control_database = control_database
        self.tenant_database = tenant_database
        self.tenant_id = tenant_id

    def _control_repository(
        self,
        key: str,
        *,
        record_type: str,
        id_field: str,
        checksum_field: str = "checksum",
    ) -> ImmutableKcpRepository:
        return ImmutableKcpRepository(
            self.control_database,
            collection_name=CONTROL_COLLECTIONS[key],
            record_type=record_type,
            id_field=id_field,
            checksum_field=checksum_field,
        )

    def _tenant_repository(
        self,
        key: str,
        *,
        record_type: str,
        id_field: str,
        checksum_field: str = "checksum",
    ) -> ImmutableKcpRepository:
        return ImmutableKcpRepository(
            self.tenant_database,
            collection_name=TENANT_COLLECTIONS[key],
            record_type=record_type,
            id_field=id_field,
            checksum_field=checksum_field,
            tenant_id=self.tenant_id,
        )

    @staticmethod
    def _validated(model: type[BaseModel], value: BaseModel | dict[str, Any]):
        if isinstance(value, model):
            return value
        if isinstance(value, BaseModel):
            return model.model_validate(value.model_dump(mode="json"))
        return model.model_validate(value)

    @staticmethod
    def _require_checksum(value: BaseModel, *, field: str = "checksum") -> None:
        try:
            verify_document_checksum(value, field=field)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def put_component_definition(
        self,
        value: ComponentDefinition | dict[str, Any],
    ) -> ImmutableWriteResult:
        record = self._validated(ComponentDefinition, value)
        self._require_checksum(record)
        return self._control_repository(
            "component_definition",
            record_type="ComponentDefinition",
            id_field="definitionId",
        ).create(record)

    def get_component_definition(
        self,
        definition_id: str,
    ) -> ComponentDefinition | None:
        payload = self._control_repository(
            "component_definition",
            record_type="ComponentDefinition",
            id_field="definitionId",
        ).get(definition_id)
        return ComponentDefinition.model_validate(payload) if payload else None

    def list_component_definitions(self) -> list[ComponentDefinition]:
        payloads = self._control_repository(
            "component_definition",
            record_type="ComponentDefinition",
            id_field="definitionId",
        ).list()
        return [ComponentDefinition.model_validate(payload) for payload in payloads]

    def _definition(self, key: str, version: str) -> ComponentDefinition:
        collection = self.control_database[
            CONTROL_COLLECTIONS["component_definition"]
        ]
        row = collection.find_one(
            {
                "recordType": "ComponentDefinition",
                "payload.key": key,
                "payload.version": version,
            }
        )
        if not row:
            raise NotFoundError(
                f"ComponentDefinition '{key}@{version}' is not persisted."
            )
        return ComponentDefinition.model_validate(row["payload"])

    def put_component_release_set(
        self,
        value: ComponentReleaseSet | dict[str, Any],
    ) -> ImmutableWriteResult:
        record = self._validated(ComponentReleaseSet, value)
        self._require_checksum(record)
        dependencies: list[ComponentReleaseSet] = []
        repository = self._control_repository(
            "component_release_set",
            record_type="ComponentReleaseSet",
            id_field="componentReleaseSetId",
        )
        for dependency_id in record.extends:
            dependency = repository.get(dependency_id)
            if not dependency:
                raise NotFoundError(
                    f"ComponentReleaseSet dependency '{dependency_id}' is missing."
                )
            dependencies.append(ComponentReleaseSet.model_validate(dependency))
        for entry in record.entries:
            definition = self._definition(
                entry.definition.key,
                entry.definition.version,
            )
            if definition.checksum != entry.definition.checksum:
                raise ValidationError(
                    f"Definition checksum mismatch for '{entry.definition.key}'."
                )
        try:
            validate_release_set_composition([*dependencies, record])
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        return repository.create(record)

    def get_component_release_set(
        self,
        release_set_id: str,
    ) -> ComponentReleaseSet | None:
        payload = self._control_repository(
            "component_release_set",
            record_type="ComponentReleaseSet",
            id_field="componentReleaseSetId",
        ).get(release_set_id)
        return ComponentReleaseSet.model_validate(payload) if payload else None

    def list_component_release_sets(self) -> list[ComponentReleaseSet]:
        payloads = self._control_repository(
            "component_release_set",
            record_type="ComponentReleaseSet",
            id_field="componentReleaseSetId",
        ).list()
        return [ComponentReleaseSet.model_validate(payload) for payload in payloads]

    def put_binding_definition(
        self,
        value: BindingDefinition | dict[str, Any],
    ) -> ImmutableWriteResult:
        record = self._validated(BindingDefinition, value)
        self._require_checksum(record)
        repository = self._control_repository(
            "binding_definition",
            record_type="BindingDefinition",
            id_field="bindingKey",
        )
        return repository.create(
            record,
            record_id=f"{record.bindingKey}@{record.version}",
        )

    def _binding(self, key: str, version: str) -> BindingDefinition:
        stored_id = f"{key}@{version}"
        payload = self._control_repository(
            "binding_definition",
            record_type="BindingDefinition",
            id_field="bindingKey",
        ).get(stored_id)
        if not payload:
            raise NotFoundError(
                f"BindingDefinition '{key}@{version}' is not persisted."
            )
        return BindingDefinition.model_validate(payload)

    def get_binding_definition(
        self,
        key: str,
        version: str,
    ) -> BindingDefinition | None:
        payload = self._control_repository(
            "binding_definition",
            record_type="BindingDefinition",
            id_field="bindingKey",
        ).get(f"{key}@{version}")
        return BindingDefinition.model_validate(payload) if payload else None

    def list_binding_definitions(self) -> list[BindingDefinition]:
        payloads = self._control_repository(
            "binding_definition",
            record_type="BindingDefinition",
            id_field="bindingKey",
        ).list()
        return [BindingDefinition.model_validate(payload) for payload in payloads]

    def _release_sets(
        self,
        pins: list[Any],
    ) -> list[ComponentReleaseSet]:
        repository = self._control_repository(
            "component_release_set",
            record_type="ComponentReleaseSet",
            id_field="componentReleaseSetId",
        )
        records: list[ComponentReleaseSet] = []
        for pin in pins:
            payload = repository.get(pin.id)
            if not payload:
                raise NotFoundError(
                    f"ComponentReleaseSet '{pin.id}' is not persisted."
                )
            record = ComponentReleaseSet.model_validate(payload)
            if record.checksum != pin.checksum:
                raise ValidationError(
                    f"ComponentReleaseSet checksum mismatch for '{pin.id}'."
                )
            records.append(record)
        try:
            validate_release_set_composition(records)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        return records

    def put_runtime_release_manifest(
        self,
        value: RuntimeReleaseManifest | dict[str, Any],
    ) -> ImmutableWriteResult:
        record = self._validated(RuntimeReleaseManifest, value)
        self._require_checksum(record)
        release_sets = self._release_sets(record.compatibleComponentReleaseSets)
        for resolver in record.resolvers:
            self._binding(resolver.bindingKey, resolver.bindingVersion)
        try:
            validate_runtime_manifest(record, release_sets)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        return self._control_repository(
            "runtime_release_manifest",
            record_type="RuntimeReleaseManifest",
            id_field="runtimeReleaseManifestId",
        ).create(record)

    def get_runtime_release_manifest(
        self,
        manifest_id: str,
    ) -> RuntimeReleaseManifest | None:
        payload = self._control_repository(
            "runtime_release_manifest",
            record_type="RuntimeReleaseManifest",
            id_field="runtimeReleaseManifestId",
        ).get(manifest_id)
        return RuntimeReleaseManifest.model_validate(payload) if payload else None

    def list_runtime_release_manifests(self) -> list[RuntimeReleaseManifest]:
        payloads = self._control_repository(
            "runtime_release_manifest",
            record_type="RuntimeReleaseManifest",
            id_field="runtimeReleaseManifestId",
        ).list()
        return [
            RuntimeReleaseManifest.model_validate(payload)
            for payload in payloads
        ]

    def _runtime_manifest(self, pin: Any) -> RuntimeReleaseManifest:
        payload = self._control_repository(
            "runtime_release_manifest",
            record_type="RuntimeReleaseManifest",
            id_field="runtimeReleaseManifestId",
        ).get(pin.id)
        if not payload:
            raise NotFoundError(
                f"RuntimeReleaseManifest '{pin.id}' is not persisted."
            )
        manifest = RuntimeReleaseManifest.model_validate(payload)
        if manifest.checksum != pin.checksum:
            raise ValidationError(
                f"RuntimeReleaseManifest checksum mismatch for '{pin.id}'."
            )
        return manifest

    def put_token_set(
        self,
        value: TokenSet | dict[str, Any],
    ) -> ImmutableWriteResult:
        record = self._validated(TokenSet, value)
        self._require_checksum(record)
        if record.scope == "tenant":
            repository = self._tenant_repository(
                "token_set",
                record_type="TokenSet",
                id_field="tokenRevision",
            )
        else:
            repository = self._control_repository(
                "token_set",
                record_type="TokenSet",
                id_field="tokenRevision",
            )
        return repository.create(record)

    def get_token_set(
        self,
        revision: str,
        *,
        tenant_scoped: bool | None = None,
    ) -> TokenSet | None:
        repositories = []
        if tenant_scoped is not False:
            repositories.append(
                self._tenant_repository(
                    "token_set",
                    record_type="TokenSet",
                    id_field="tokenRevision",
                )
            )
        if tenant_scoped is not True:
            repositories.append(
                self._control_repository(
                    "token_set",
                    record_type="TokenSet",
                    id_field="tokenRevision",
                )
            )
        for repository in repositories:
            payload = repository.get(revision)
            if payload:
                return TokenSet.model_validate(payload)
        return None

    def list_token_sets(self, *, tenant_scoped: bool) -> list[TokenSet]:
        repository = (
            self._tenant_repository(
                "token_set",
                record_type="TokenSet",
                id_field="tokenRevision",
            )
            if tenant_scoped
            else self._control_repository(
                "token_set",
                record_type="TokenSet",
                id_field="tokenRevision",
            )
        )
        return [
            TokenSet.model_validate(payload)
            for payload in repository.list()
        ]

    def _tenant_token(self, revision: str) -> TokenSet:
        payload = self._tenant_repository(
            "token_set",
            record_type="TokenSet",
            id_field="tokenRevision",
        ).get(revision)
        if not payload:
            raise NotFoundError(f"TokenSet '{revision}' is not persisted.")
        return TokenSet.model_validate(payload)

    def put_preset(
        self,
        value: ComponentPreset | OptionPreset | dict[str, Any],
    ) -> ImmutableWriteResult:
        if isinstance(value, ComponentPreset) or (
            isinstance(value, dict) and "presetId" in value
        ):
            record = self._validated(ComponentPreset, value)
            record_type = "ComponentPreset"
            id_field = "presetId"
        else:
            record = self._validated(OptionPreset, value)
            record_type = "OptionPreset"
            id_field = "optionPresetId"
        self._require_checksum(record)
        key = "preset"
        repository = (
            self._tenant_repository(
                key,
                record_type=record_type,
                id_field=id_field,
            )
            if record.scope == "tenant"
            else self._control_repository(
                key,
                record_type=record_type,
                id_field=id_field,
            )
        )
        return repository.create(record)

    def get_preset(
        self,
        *,
        record_type: str,
        record_id: str,
        tenant_scoped: bool,
    ) -> ComponentPreset | OptionPreset | None:
        if record_type == "ComponentPreset":
            model = ComponentPreset
            id_field = "presetId"
        elif record_type == "OptionPreset":
            model = OptionPreset
            id_field = "optionPresetId"
        else:
            raise ValidationError(
                f"Unsupported preset record type '{record_type}'."
            )
        repository = (
            self._tenant_repository(
                "preset",
                record_type=record_type,
                id_field=id_field,
            )
            if tenant_scoped
            else self._control_repository(
                "preset",
                record_type=record_type,
                id_field=id_field,
            )
        )
        payload = repository.get(record_id)
        return model.model_validate(payload) if payload else None

    def list_presets(
        self,
        *,
        record_type: str,
        tenant_scoped: bool,
    ) -> list[ComponentPreset | OptionPreset]:
        if record_type == "ComponentPreset":
            model = ComponentPreset
            id_field = "presetId"
        elif record_type == "OptionPreset":
            model = OptionPreset
            id_field = "optionPresetId"
        else:
            raise ValidationError(
                f"Unsupported preset record type '{record_type}'."
            )
        repository = (
            self._tenant_repository(
                "preset",
                record_type=record_type,
                id_field=id_field,
            )
            if tenant_scoped
            else self._control_repository(
                "preset",
                record_type=record_type,
                id_field=id_field,
            )
        )
        return [model.model_validate(payload) for payload in repository.list()]

    def _preset_exists(self, record_type: str, record_id: str) -> bool:
        id_field = "presetId" if record_type == "ComponentPreset" else "optionPresetId"
        for tenant_scoped in (True, False):
            repository = (
                self._tenant_repository(
                    "preset",
                    record_type=record_type,
                    id_field=id_field,
                )
                if tenant_scoped
                else self._control_repository(
                    "preset",
                    record_type=record_type,
                    id_field=id_field,
                )
            )
            if repository.get(record_id):
                return True
        return False

    def put_preset_snapshot(
        self,
        *,
        snapshot_id: str,
        preset_refs: list[dict[str, str]],
    ) -> ImmutableWriteResult:
        if not preset_refs:
            raise ValidationError("Preset snapshot requires at least one preset.")
        for pin in preset_refs:
            record_type = str(pin.get("recordType") or "")
            record_id = str(pin.get("id") or "")
            if record_type not in {"ComponentPreset", "OptionPreset"}:
                raise ValidationError(
                    f"Unsupported preset snapshot record type '{record_type}'."
                )
            if not self._preset_exists(record_type, record_id):
                raise NotFoundError(
                    f"{record_type} '{record_id}' is not persisted."
                )
        payload = {
            "snapshotId": snapshot_id,
            "presetRefs": preset_refs,
        }
        payload["checksum"] = canonical_checksum(payload)
        return self._tenant_repository(
            "preset_snapshot",
            record_type="PresetSnapshotStorageRecord",
            id_field="snapshotId",
        ).create(payload)

    def _preset_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        payload = self._tenant_repository(
            "preset_snapshot",
            record_type="PresetSnapshotStorageRecord",
            id_field="snapshotId",
        ).get(snapshot_id)
        if not payload:
            raise NotFoundError(
                f"Preset snapshot '{snapshot_id}' is not persisted."
            )
        return payload

    def get_preset_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        return self._tenant_repository(
            "preset_snapshot",
            record_type="PresetSnapshotStorageRecord",
            id_field="snapshotId",
        ).get(snapshot_id)

    def _blueprint_revision_exists(self, revision: str) -> bool:
        prefix = f"blueprint.{self.tenant_id}."
        if not revision.startswith(prefix):
            return False
        raw_version = revision.removeprefix(prefix)
        if not raw_version.isdigit():
            return False
        version = int(raw_version)
        query = {
            "tenant.id": self.tenant_id,
            "metadata.blueprintVersion": version,
        }
        return bool(
            self.tenant_database["business_blueprints_v2"].find_one(query)
            or self.tenant_database["business_blueprint_history"].find_one(query)
        )

    def _validate_complete_pins(self, pins: Any) -> None:
        runtime = self._runtime_manifest(pins.runtimeReleaseManifest)
        release_sets = self._release_sets(pins.componentReleaseSets)
        expected = [
            item.model_dump(mode="json")
            for item in runtime.compatibleComponentReleaseSets
        ]
        actual = [item.model_dump(mode="json") for item in pins.componentReleaseSets]
        if actual != expected:
            raise ValidationError(
                "Complete pins do not match the RuntimeReleaseManifest release sets."
            )
        self._tenant_token(pins.tokenRevision)
        self._preset_snapshot(pins.presetSnapshot)
        if not self._blueprint_revision_exists(pins.blueprintRevision):
            raise NotFoundError(
                f"Blueprint revision '{pins.blueprintRevision}' is not available."
            )
        try:
            validate_runtime_manifest(runtime, release_sets)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def put_page_revision(
        self,
        value: PageRevision | dict[str, Any],
    ) -> ImmutableWriteResult:
        record = self._validated(PageRevision, value)
        self._require_checksum(record)
        self._validate_complete_pins(record.pins)
        repository = self._tenant_repository(
            "page_revision",
            record_type="PageRevision",
            id_field="pageRevisionId",
        )
        if repository.get(record.pageRevisionId):
            return repository.create(record)
        latest = repository.latest(
            site_id=record.siteId,
            secondary_field="pageKey",
            secondary_value=record.pageKey,
        )
        expected = record.expectedParentRevision
        if latest is None and expected is not None:
            raise ConflictError(
                "The first KCP page revision cannot name an unavailable parent."
            )
        if latest is not None and expected != latest.get("pageRevisionId"):
            raise ConflictError(
                "Page revision expectedParentRevision does not match the latest "
                "immutable revision."
            )
        return repository.create(record)

    def get_page_revision(self, page_revision_id: str) -> PageRevision | None:
        payload = self._tenant_repository(
            "page_revision",
            record_type="PageRevision",
            id_field="pageRevisionId",
        ).get(page_revision_id)
        return PageRevision.model_validate(payload) if payload else None

    def list_page_revisions(
        self,
        *,
        site_id: str,
        page_key: str,
    ) -> list[dict[str, Any]]:
        rows = self._tenant_repository(
                "page_revision",
                record_type="PageRevision",
                id_field="pageRevisionId",
            ).list_with_metadata()
        return [
            {
                "revision": PageRevision.model_validate(row["payload"]),
                "createdAt": row["createdAt"],
            }
            for row in rows
            if row["payload"].get("siteId") == site_id
            and row["payload"].get("pageKey") == page_key
        ]

    def latest_page_revision_for_workspace(
        self,
        page_key: str,
    ) -> PageRevision | None:
        """Return the sole site's latest immutable revision for a Studio page.

        Studio may derive catalogue pins from a persisted page revision, but it
        must not guess between multiple sites owned by the same tenant. A
        future multi-site caller must provide an explicit site identifier.
        """

        rows = [
            PageRevision.model_validate(payload)
            for payload in self._tenant_repository(
                "page_revision",
                record_type="PageRevision",
                id_field="pageRevisionId",
            ).list()
            if payload.get("pageKey") == page_key
        ]
        site_ids = {row.siteId for row in rows}
        if len(site_ids) > 1:
            raise ConflictError(
                f"Page '{page_key}' has KCP revisions for multiple sites; "
                "Studio requires an explicit site selection."
            )
        return rows[-1] if rows else None

    def latest_page_revision(
        self,
        *,
        site_id: str,
        page_key: str,
    ) -> PageRevision | None:
        payload = self._tenant_repository(
            "page_revision",
            record_type="PageRevision",
            id_field="pageRevisionId",
        ).latest(
            site_id=site_id,
            secondary_field="pageKey",
            secondary_value=page_key,
        )
        return PageRevision.model_validate(payload) if payload else None

    def put_global_region_revision(
        self,
        value: GlobalRegionRevision | dict[str, Any],
    ) -> ImmutableWriteResult:
        record = self._validated(GlobalRegionRevision, value)
        self._require_checksum(record)
        self._validate_complete_pins(record.pins)
        return self._tenant_repository(
            "global_region_revision",
            record_type="GlobalRegionRevision",
            id_field="globalRegionRevisionId",
        ).create(record)

    def get_global_region_revision(
        self,
        global_region_revision_id: str,
    ) -> GlobalRegionRevision | None:
        return self._global_region(global_region_revision_id)

    def _global_region(
        self,
        global_region_revision_id: str,
    ) -> GlobalRegionRevision | None:
        payload = self._tenant_repository(
            "global_region_revision",
            record_type="GlobalRegionRevision",
            id_field="globalRegionRevisionId",
        ).get(global_region_revision_id)
        return GlobalRegionRevision.model_validate(payload) if payload else None

    def put_site_release_manifest(
        self,
        value: SiteReleaseManifest | dict[str, Any],
    ) -> ImmutableWriteResult:
        record = self._validated(SiteReleaseManifest, value)
        self._require_checksum(record, field="siteChecksum")
        self._validate_complete_pins(record.pins)
        repository = self._tenant_repository(
            "site_release_manifest",
            record_type="SiteReleaseManifest",
            id_field="siteReleaseId",
            checksum_field="siteChecksum",
        )
        if repository.get(record.siteReleaseId):
            return repository.create(record)
        latest = repository.latest(site_id=record.siteId)
        if latest is None and record.parentSiteReleaseId is not None:
            raise ConflictError(
                "The first SiteReleaseManifest cannot name an unavailable parent."
            )
        if (
            latest is not None
            and record.parentSiteReleaseId != latest.get("siteReleaseId")
        ):
            raise ConflictError(
                "SiteReleaseManifest parent does not match the latest immutable "
                "site release."
            )

        runtime = self._runtime_manifest(record.pins.runtimeReleaseManifest)
        release_sets = self._release_sets(record.pins.componentReleaseSets)
        try:
            validate_site_release(record, runtime, release_sets)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        for route, pointer in record.routes.items():
            page = self.get_page_revision(pointer.pageRevisionId)
            if not page:
                raise NotFoundError(
                    f"Route '{route}' references missing PageRevision "
                    f"'{pointer.pageRevisionId}'."
                )
            if (
                page.siteId != record.siteId
                or page.pageType != pointer.pageType
                or page.locale != pointer.locale
                or canonical_json(page.pins) != canonical_json(record.pins)
            ):
                raise ValidationError(
                    f"Route '{route}' does not match its page revision or pins."
                )
        for region_key, revision_id in record.globalRegions.items():
            region = self._global_region(revision_id)
            if not region:
                raise NotFoundError(
                    f"Global region '{region_key}' references missing revision "
                    f"'{revision_id}'."
                )
            if (
                region.siteId != record.siteId
                or canonical_json(region.pins) != canonical_json(record.pins)
            ):
                raise ValidationError(
                    f"Global region '{region_key}' does not match site or pins."
                )
        return repository.create(record)

    def latest_site_release(self, site_id: str) -> SiteReleaseManifest | None:
        payload = self._tenant_repository(
            "site_release_manifest",
            record_type="SiteReleaseManifest",
            id_field="siteReleaseId",
            checksum_field="siteChecksum",
        ).latest(site_id=site_id)
        return SiteReleaseManifest.model_validate(payload) if payload else None

    def get_site_release(
        self,
        site_release_id: str,
    ) -> SiteReleaseManifest | None:
        payload = self._tenant_repository(
            "site_release_manifest",
            record_type="SiteReleaseManifest",
            id_field="siteReleaseId",
            checksum_field="siteChecksum",
        ).get(site_release_id)
        return SiteReleaseManifest.model_validate(payload) if payload else None

    def put_runtime_availability(
        self,
        db: Session,
        value: RuntimeAvailabilityRecord | dict[str, Any],
    ) -> tuple[RuntimeAvailabilityRecord, bool]:
        record = self._validated(RuntimeAvailabilityRecord, value)
        runtime = self._runtime_manifest(record.runtimeReleaseManifest)
        release_sets = self._release_sets(record.componentReleaseSets)
        try:
            validate_runtime_manifest(runtime, release_sets)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        site_release = self.latest_site_release(record.siteId)
        if not site_release:
            raise NotFoundError(
                f"No SiteReleaseManifest exists for site '{record.siteId}'."
            )
        if (
            site_release.pins.runtimeReleaseManifest
            != record.runtimeReleaseManifest
            or site_release.pins.componentReleaseSets
            != record.componentReleaseSets
        ):
            raise ValidationError(
                "RuntimeAvailabilityRecord does not attest the latest site release."
            )
        if record.rollbackRuntimeReleaseManifest:
            self._runtime_manifest(record.rollbackRuntimeReleaseManifest)

        payload = record.model_dump(mode="json", exclude_none=False)
        serialized = canonical_json(payload)
        checksum = canonical_checksum(payload).removeprefix("sha256:")
        observation_key = (
            f"kcp:{self.tenant_id}:{record.runtimeAvailabilityId}"
        )
        existing = db.scalar(
            select(HealthObservationModel).where(
                HealthObservationModel.observation_key == observation_key
            )
        )
        if existing:
            existing_payload = next(
                (
                    item.get("record")
                    for item in existing.checks_json or []
                    if item.get("kind") == "kcp.runtimeAvailability"
                ),
                None,
            )
            if (
                existing.payload_checksum == checksum
                and isinstance(existing_payload, dict)
                and canonical_json(existing_payload) == serialized
            ):
                return RuntimeAvailabilityRecord.model_validate(existing_payload), True
            raise ConflictError(
                f"RuntimeAvailabilityRecord '{record.runtimeAvailabilityId}' is "
                "immutable and already exists with different content."
            )

        resource_key = (
            f"kcp-runtime:{self.tenant_id}:{record.siteId}:{record.environment}"
        )
        resource = db.scalar(
            select(OperationalResourceModel).where(
                OperationalResourceModel.resource_key == resource_key
            )
        )
        if resource is None:
            resource = OperationalResourceModel(
                resource_key=resource_key,
                name=f"KCP runtime {record.siteId}",
                resource_type="kcp_runtime",
                service="kalp-operations",
                environment=record.environment,
                region="platform",
                scope_type="tenant",
                tenant_id=self.tenant_id,
                active=True,
                metadata_json={
                    "siteId": record.siteId,
                    "authority": "RuntimeAvailabilityRecord",
                    "inactiveFoundation": True,
                },
            )
            db.add(resource)
            db.flush()
        observed_at = datetime.fromisoformat(record.verifiedAt.replace("Z", "+00:00"))
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=UTC)
        observation = HealthObservationModel(
            observation_key=observation_key,
            resource_id=resource.id,
            status=record.status,
            observed_at=observed_at,
            valid_until=observed_at + timedelta(days=36500),
            checks_json=[
                {
                    "kind": "kcp.runtimeAvailability",
                    "record": payload,
                }
            ],
            evidence_refs=[],
            producer="kcp-persistence-foundation",
            correlation_id=record.runtimeAvailabilityId,
            payload_checksum=checksum,
        )
        db.add(observation)
        db.commit()
        return record, False

    def get_runtime_availability(
        self,
        db: Session,
        runtime_availability_id: str,
    ) -> RuntimeAvailabilityRecord | None:
        observation_key = (
            f"kcp:{self.tenant_id}:{runtime_availability_id}"
        )
        observation = db.scalar(
            select(HealthObservationModel).where(
                HealthObservationModel.observation_key == observation_key
            )
        )
        if not observation:
            return None
        payload = next(
            (
                item.get("record")
                for item in observation.checks_json or []
                if item.get("kind") == "kcp.runtimeAvailability"
            ),
            None,
        )
        return (
            RuntimeAvailabilityRecord.model_validate(payload)
            if isinstance(payload, dict)
            else None
        )

    def find_runtime_availability(
        self,
        db: Session,
        *,
        site_id: str,
        environment: str,
        runtime_manifest: Any,
        component_release_sets: list[Any],
    ) -> RuntimeAvailabilityRecord | None:
        """Find immutable evidence matching the complete requested pin tuple.

        Mutable OperationalResource state is deliberately ignored. Historical
        HealthObservation payloads remain the only availability authority.
        """

        prefix = f"kcp:{self.tenant_id}:"
        rows = db.scalars(
            select(HealthObservationModel)
            .where(HealthObservationModel.observation_key.like(f"{prefix}%"))
            .order_by(HealthObservationModel.observed_at.desc())
        ).all()
        for row in rows:
            payload = next(
                (
                    item.get("record")
                    for item in row.checks_json or []
                    if item.get("kind") == "kcp.runtimeAvailability"
                ),
                None,
            )
            if not isinstance(payload, dict):
                continue
            record = RuntimeAvailabilityRecord.model_validate(payload)
            if (
                record.siteId == site_id
                and record.environment == environment
                and record.runtimeReleaseManifest.model_dump(mode="json")
                == runtime_manifest
                and [
                    item.model_dump(mode="json")
                    for item in record.componentReleaseSets
                ]
                == component_release_sets
            ):
                return record if record.status == "healthy" else None
        return None
