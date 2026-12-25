from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable, TypeVar

from pydantic import BaseModel

from app.schemas.kcp import (
    ComponentReleaseSet,
    PageRevision,
    RuntimeAvailabilityRecord,
    RuntimeReleaseManifest,
    SiteReleaseManifest,
)


DocumentT = TypeVar("DocumentT", bound=BaseModel)
CHECKSUM_FIELDS = ("checksum", "siteChecksum")


class KcpFixtureError(ValueError):
    pass


def json_value(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_none=False)
    return deepcopy(value)


def canonical_payload(value: Any, *, exclude_fields: Iterable[str] = ()) -> Any:
    payload = json_value(value)
    if isinstance(payload, dict):
        payload = {key: item for key, item in payload.items() if key not in set(exclude_fields)}
    return payload


def canonical_json(value: Any, *, exclude_fields: Iterable[str] = ()) -> str:
    return json.dumps(
        canonical_payload(value, exclude_fields=exclude_fields),
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def canonical_checksum(value: Any, *, exclude_fields: Iterable[str] = CHECKSUM_FIELDS) -> str:
    serialized = canonical_json(value, exclude_fields=exclude_fields).encode("utf-8")
    return f"sha256:{hashlib.sha256(serialized).hexdigest()}"


def verify_document_checksum(value: Any, *, field: str = "checksum") -> None:
    payload = json_value(value)
    expected = payload.get(field) if isinstance(payload, dict) else None
    if not expected:
        raise KcpFixtureError(f"document has no {field}")
    actual = canonical_checksum(payload, exclude_fields=(field,))
    if expected != actual:
        raise KcpFixtureError(f"{field} mismatch: expected {expected}, calculated {actual}")


def load_fixture(path: Path, model: type[DocumentT]) -> DocumentT:
    value = model.model_validate_json(path.read_text(encoding="utf-8"))
    checksum_field = "siteChecksum" if isinstance(value, SiteReleaseManifest) else "checksum"
    if hasattr(value, checksum_field):
        verify_document_checksum(value, field=checksum_field)
    return value


def semver_tuple(value: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.-]+)?", value)
    if not match:
        raise KcpFixtureError(f"invalid semantic version: {value}")
    return tuple(int(part) for part in match.groups())


def version_in_range(version: str, expression: str) -> bool:
    match = re.fullmatch(r">=(\S+) <(\S+)", expression)
    if not match:
        raise KcpFixtureError(f"unsupported renderer range: {expression}")
    current = semver_tuple(version)
    return semver_tuple(match.group(1)) <= current < semver_tuple(match.group(2))


def validate_release_set_composition(release_sets: list[ComponentReleaseSet]) -> None:
    if not release_sets:
        raise KcpFixtureError("at least one ComponentReleaseSet is required")
    ordered = sorted(release_sets, key=lambda item: item.order)
    if ordered != release_sets:
        raise KcpFixtureError("ComponentReleaseSet order must be declared deterministically")
    if ordered[0].kind != "foundation":
        raise KcpFixtureError("the first ComponentReleaseSet must be foundation")
    ids = [item.componentReleaseSetId for item in ordered]
    if len(ids) != len(set(ids)):
        raise KcpFixtureError("duplicate ComponentReleaseSet ID")
    owners: dict[str, str] = {}
    for release_set in ordered:
        verify_document_checksum(release_set)
        for dependency in release_set.extends:
            if dependency not in ids[: ids.index(release_set.componentReleaseSetId)]:
                raise KcpFixtureError(
                    f"{release_set.componentReleaseSetId} extends unavailable or "
                    f"later set {dependency}"
                )
        for entry in release_set.entries:
            previous = owners.get(entry.definition.key)
            if previous:
                raise KcpFixtureError(
                    f"component key collision: {entry.definition.key} appears in {previous} "
                    f"and {release_set.componentReleaseSetId}"
                )
            owners[entry.definition.key] = release_set.componentReleaseSetId


def validate_runtime_manifest(
    manifest: RuntimeReleaseManifest,
    release_sets: list[ComponentReleaseSet],
) -> None:
    verify_document_checksum(manifest)
    validate_release_set_composition(release_sets)
    actual = [
        {"id": item.componentReleaseSetId, "checksum": item.checksum}
        for item in release_sets
    ]
    expected = [item.model_dump(mode="json") for item in manifest.compatibleComponentReleaseSets]
    if actual != expected:
        raise KcpFixtureError("RuntimeReleaseManifest release-set pins do not match supplied sets")
    renderer_version = manifest.renderer.version
    for release_set in release_sets:
        for entry in release_set.entries:
            if not version_in_range(renderer_version, entry.rendererRange):
                raise KcpFixtureError(
                    f"{entry.definition.key} does not support renderer {renderer_version}"
                )


def validate_site_release(
    site_release: SiteReleaseManifest,
    runtime_manifest: RuntimeReleaseManifest,
    release_sets: list[ComponentReleaseSet],
) -> None:
    verify_document_checksum(site_release, field="siteChecksum")
    validate_runtime_manifest(runtime_manifest, release_sets)
    runtime_pin = site_release.pins.runtimeReleaseManifest
    if (
        runtime_pin.id != runtime_manifest.runtimeReleaseManifestId
        or runtime_pin.checksum != runtime_manifest.checksum
    ):
        raise KcpFixtureError("SiteReleaseManifest runtime pin does not match runtime manifest")
    expected_sets = [
        {"id": item.componentReleaseSetId, "checksum": item.checksum}
        for item in release_sets
    ]
    actual_sets = [item.model_dump(mode="json") for item in site_release.pins.componentReleaseSets]
    if actual_sets != expected_sets:
        raise KcpFixtureError("SiteReleaseManifest component release sets do not match")


def validate_runtime_availability(
    availability: RuntimeAvailabilityRecord,
    site_release: SiteReleaseManifest,
) -> None:
    if availability.siteId != site_release.siteId:
        raise KcpFixtureError("RuntimeAvailabilityRecord site does not match site release")
    if availability.runtimeReleaseManifest != site_release.pins.runtimeReleaseManifest:
        raise KcpFixtureError("RuntimeAvailabilityRecord runtime pin does not attest site release")
    if availability.componentReleaseSets != site_release.pins.componentReleaseSets:
        raise KcpFixtureError("RuntimeAvailabilityRecord release sets do not attest site release")
    if availability.status != "healthy":
        raise KcpFixtureError("target runtime is not healthy")


def page_contract_v2_to_kcp(
    page: dict[str, Any],
    *,
    page_revision_id: str,
    site_id: str,
    page_type: str,
    locale: str,
    pins: dict[str, Any],
    created_by: str,
) -> dict[str, Any]:
    source = deepcopy(page)
    raw_sections = source.pop("content", source.pop("sections", []))
    if not isinstance(raw_sections, list):
        raise KcpFixtureError("Page Contract V2 content/sections must be a list")
    nodes: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_sections):
        if not isinstance(raw, dict):
            raise KcpFixtureError(f"page section at index {index} is not an object")
        section = deepcopy(raw)
        section_id = str(section.get("id") or f"section-{index + 1}")
        section_type = str(section.get("type") or section.get("kind") or "unknown.component")
        version = str(section.get("version") or "1.0.0")
        if re.fullmatch(r"\d+\.\d+", version):
            version = f"{version}.0"
        known = {
            "id", "type", "version", "enabled", "variant", "props", "content",
            "dataSource", "visibility", "style", "analytics", "provenance",
        }
        nodes.append(
            {
                "id": section_id,
                "nodeKind": "component",
                "component": {"key": section_type, "version": version},
                "enabled": section.get("enabled", True),
                "variant": section.get("variant") or section.get("layout") or "default",
                "content": deepcopy(section.get("content") or {}),
                "props": deepcopy(section.get("props") or {}),
                "bindings": {
                    "legacyDataSource": deepcopy(
                        section.get("dataSource") or {"kind": "none"}
                    )
                },
                "overrides": {"legacyStyle": deepcopy(section.get("style") or {})},
                "visibility": deepcopy(section.get("visibility") or {}),
                "analytics": deepcopy(section.get("analytics") or {}),
                "provenance": deepcopy(section.get("provenance") or {}),
                "extensionData": {
                    "legacySection": section,
                    "unknownFields": {
                        key: deepcopy(value) for key, value in section.items() if key not in known
                    },
                },
            }
        )
    page_key = str(source.get("key") or source.get("document_key") or source.get("slug") or "page")
    route = str(source.get("route") or ("/" if page_key == "home" else f"/{page_key}"))
    envelope = {
        "pageRevisionId": page_revision_id,
        "siteId": site_id,
        "pageKey": page_key,
        "route": route,
        "pageType": page_type,
        "locale": locale,
        "status": "draft",
        "expectedParentRevision": None,
        "pins": deepcopy(pins),
        "tree": {
            "nodes": nodes,
            "extensionData": {
                "legacyPageContractV2": source,
                "sectionField": "content" if "content" in page else "sections",
            },
        },
        "checksum": "sha256:" + ("0" * 64),
        "createdBy": created_by,
    }
    envelope["checksum"] = canonical_checksum(envelope, exclude_fields=("checksum",))
    return PageRevision.model_validate(envelope).model_dump(mode="json", exclude_none=False)


def kcp_to_page_contract_v2(page_revision: PageRevision | dict[str, Any]) -> dict[str, Any]:
    revision = (
        page_revision
        if isinstance(page_revision, PageRevision)
        else PageRevision.model_validate(page_revision)
    )
    legacy_page = deepcopy(revision.tree.extensionData.get("legacyPageContractV2") or {})
    field = str(revision.tree.extensionData.get("sectionField") or "content")
    sections: list[dict[str, Any]] = []
    for node in revision.tree.nodes:
        section = deepcopy(node.extensionData.get("legacySection") or {})
        section.update(
            {
                "id": node.id,
                "type": node.component.key,
                "version": node.component.version,
                "enabled": node.enabled,
                "variant": node.variant,
                "props": deepcopy(node.props),
                "content": deepcopy(node.content),
                "dataSource": deepcopy(node.bindings.get("legacyDataSource") or {"kind": "none"}),
                "visibility": deepcopy(node.visibility),
                "style": deepcopy(node.overrides.get("legacyStyle") or {}),
                "analytics": deepcopy(node.analytics),
                "provenance": deepcopy(node.provenance),
            }
        )
        sections.append(section)
    legacy_page[field] = sections
    return legacy_page
