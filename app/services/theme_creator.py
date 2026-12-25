"""Scoped portable-package workflow over the existing Template Library.

Only the registered Atelier document adapter is accepted in this first slice.
No runtime release, site publication or remote code execution happens here.
"""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
import hashlib
import json
import re
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.repositories.template_library import TEMPLATES, REVISIONS, ensure_template_library_indexes
from app.repositories.kcp import ImmutableKcpRepository
from app.services.kcp_canonical import canonical_checksum

FIXTURE = Path(__file__).parents[1] / "fixtures" / "theme_creator"
CONTRACT = json.loads((FIXTURE / "atelier.contract.json").read_text(encoding="utf-8"))
BASELINE = json.loads((FIXTURE / "atelier.design.json").read_text(encoding="utf-8"))
PLANS = "theme_creator_import_plans"
PROFILE = "amali-storefront/1"


def fail(message: str, status: int = 422):
    raise HTTPException(status_code=status, detail=message)


def scope(session):
    if not session.tenant_id or session.tenant_id == "platform_control" or not session.tenant_db_name:
        fail("Select a registered business before accessing design packages.", 403)
    return str(session.tenant_id)


def safe_url(value: str, *, image=False):
    if not value:
        return
    if re.search(r"[\x00-\x20\\]", value) or value.startswith("//"):
        fail("Use a valid site path or supported URL.")
    if value.startswith("/") or (not image and value.startswith("#")):
        return
    from urllib.parse import urlsplit
    parsed = urlsplit(value)
    if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
        return
    if not image and parsed.scheme in {"mailto", "tel"} and parsed.path:
        return
    fail("Only site paths, HTTPS, anchors, email and phone links are supported.")


def bounded(value, path="", depth=0):
    if depth > 16:
        fail("Document is too deeply nested.")
    if isinstance(value, dict):
        if len(value) > 300:
            fail("Too many fields.")
        for key, item in value.items():
            if key in {"__proto__", "constructor", "prototype"} or "$" in key or "." in key:
                fail("Unsupported document key.")
            bounded(item, f"{path}/{key}", depth + 1)
    elif isinstance(value, list):
        if len(value) > 250:
            fail("Too many items.")
        for item in value:
            bounded(item, path, depth + 1)
    elif isinstance(value, str):
        if len(value) > 20000 or "\x00" in value:
            fail("Text exceeds the supported size.")
    elif value is not None and not isinstance(value, (bool, int, float)):
        fail("Unsupported document value.")


def validate_tokens(tokens):
    if not isinstance(tokens, dict) or not tokens:
        fail("A theme needs supported tokens.")
    for group, values in tokens.items():
        rules = CONTRACT["tokens"].get(group)
        if not rules or not isinstance(values, dict):
            fail(f"Unsupported theme group: {group}")
        for key, value in values.items():
            rule = rules.get(key)
            if not rule:
                fail(f"Unsupported theme token: {group}.{key}")
            kind = rule["type"]
            if kind == "color" and (not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value)):
                fail(f"Invalid colour: {group}.{key}")
            if kind == "enum" and value not in rule["values"]:
                fail(f"Unsupported option: {group}.{key}")
            if kind == "boolean" and not isinstance(value, bool):
                fail(f"Invalid toggle: {group}.{key}")
            if kind == "number" and (type(value) not in (int, float) or not rule["min"] <= value <= rule["max"]):
                fail(f"Out of range: {group}.{key}")
            if kind == "length":
                match = re.fullmatch(r"(\d+(?:\.\d+)?)(px|%)", str(value))
                if not match or match[2] != rule["unit"] or not rule["min"] <= float(match[1]) <= rule["max"]:
                    fail(f"Invalid spacing: {group}.{key}")
    return tokens


def theme_tokens(document):
    theme = document["public_theme"]
    return {group: {key: theme[group][key] for key in rules} for group, rules in CONTRACT["tokens"].items()}


def same_shape(value, base, path="document"):
    if isinstance(base, dict):
        if not isinstance(value, dict) or set(value) != set(base):
            fail(f"Unsupported or missing fields: {path}")
        for key in base:
            same_shape(value[key], base[key], f"{path}.{key}")
    elif isinstance(base, list):
        if not isinstance(value, list):
            fail(f"Expected a list: {path}")
        if base:
            for item in value:
                same_shape(item, base[0], path)
    elif type(value) is not type(base) and not (type(value) in (float, int) and type(base) in (float, int)):
        fail(f"Wrong field type: {path}")


def validate_document(document):
    try:
        return _validate_document(document)
    except (KeyError, TypeError, ValueError, AttributeError, StopIteration):
        fail("The design has malformed or unsupported fields.")


def portable_json(value):
    # Integral floats survive a JavaScript JSON parse/stringify round-trip.
    if isinstance(value, dict):
        return {key: portable_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [portable_json(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _validate_document(document):
    if len(json.dumps(document, allow_nan=False).encode()) > 3_000_000:
        fail("Choose a design smaller than 3 MB.")
    bounded(document)
    if set(document) != {"version", "public_theme", "pages", "media"} or document.get("version") != 2:
        fail("Choose an Atelier design document, version 2.")
    theme = document.get("public_theme")
    same_shape(theme, BASELINE["public_theme"], "theme")
    validate_tokens(theme_tokens(document))
    # Uneditable runtime tokens cannot be injected through a project import.
    for group, values in BASELINE["public_theme"].items():
        if isinstance(values, dict):
            for key, value in values.items():
                if key not in CONTRACT["tokens"].get(group, {}) and theme[group][key] != value:
                    fail(f"Runtime token is fixed by this renderer: {group}.{key}")
        elif theme[group] != values:
            fail(f"Runtime token is fixed: {group}")
    pages = document.get("pages")
    if not isinstance(pages, dict) or set(pages) != set(BASELINE["pages"]):
        fail("This adapter preserves the registered route set.")
    for slug, page in pages.items():
        base = BASELINE["pages"][slug]
        # Sections have type-specific prop shapes; do not infer them from the first section.
        same_shape({k: v for k, v in page.items() if k != "content"}, {k: v for k, v in base.items() if k != "content"}, slug)
        if page["slug"] != slug or set(page) != set(base):
            fail("Page identity must remain stable.")
        if len(page["navigation"]) != len(base["navigation"]):
            fail("Menu slot changes require navigation calibration.")
        for link in page["navigation"]:
            if len(link["label"]) > 60:
                fail("Navigation labels must be 60 characters or fewer.")
            safe_url(link["href"])
        sections = page.get("content")
        if not isinstance(sections, list) or {s.get("id") for s in sections if isinstance(s, dict)} != {s["id"] for s in base["content"]} or len(sections) != len(base["content"]):
            fail("Section identities must match the registered page.")
        for section in sections:
            original = next(s for s in base["content"] if s["id"] == section["id"])
            same_shape(section, original, f"{slug}.{section['id']}")
            if section["type"] != original["type"]:
                fail("Replacing component implementations requires calibration.")
            for key, value in section["props"].items():
                if "href" in key.lower():
                    safe_url(value)
                if re.fullmatch(r"image\d*", key):
                    safe_url(value, image=True)
        for product in page["products"]:
            safe_url(product["image"], image=True)
            for value in product["gallery"]:
                safe_url(value, image=True)
            if not re.fullmatch(r"[a-z0-9-]+", product["slug"]) or product["price"] < 0:
                fail("Invalid product identity or price.")
        if sorted((p["id"], p["slug"]) for p in page["products"]) != sorted((p["id"], p["slug"]) for p in base["products"]):
            fail("Product identities require catalogue calibration before replacement.")
        if sorted(c["slug"] for c in page["categories"]) != sorted(c["slug"] for c in base["categories"]):
            fail("Category identities require catalogue calibration before replacement.")
        for category in page["categories"]:
            safe_url(category["image"], image=True)
        for key in ("brand", "navigation", "footer", "products", "categories"):
            if page[key] != pages["home"][key]:
                fail(f"Shared {key} must agree across pages.")
    if not isinstance(document["media"], list):
        fail("Media must be a list.")
    for asset in document["media"]:
        same_shape(asset, BASELINE["media"][0], "media")
        if asset["kind"] not in {"reference", "url"}:
            fail("Uploaded files need media calibration. Save a browser backup or export the existing image package.")
        safe_url(asset["src"], image=True)
        for viewport in ("desktop", "mobile"):
            if any(type(v) not in (int, float) or not 0 <= v <= 100 for v in asset[viewport].values()):
                fail("Invalid image focal point.")
    return document


def analyse(document):
    validate_document(document)
    return {"renderer": PROFILE, "supported": True, "pageCount": len(document["pages"]),
            "tokenCount": sum(len(v) for v in CONTRACT["tokens"].values()),
            "features": CONTRACT["features"], "calibration": "sample-preview", "publishable": False}


class ThemeCreatorService:
    def __init__(self, control, tenant, session):
        self.control, self.tenant, self.session = control, tenant, session
        self.tenant_id = scope(session)

    def ensure_indexes(self):
        ensure_template_library_indexes(self.control)
        self.control[REVISIONS].create_index("revisionId", unique=True, sparse=True)
        self.tenant[PLANS].create_index("planId", unique=True)
        self.tenant[PLANS].create_index("expiresAt", expireAfterSeconds=0)
        self.tenant["studio_theme_revisions"].create_index([("recordType", 1), ("tenantId", 1), ("recordId", 1)], unique=True)

    def identity(self, site_id):
        return {"key": f"theme-creator.{site_id}", "authorityScope": "tenant", "tenantId": self.tenant_id, "artifactType": "website_package"}

    def current(self, site_id):
        asset = self.control[TEMPLATES].find_one(self.identity(site_id))
        if not asset or not asset.get("latestRevisionId"):
            return {"siteId": site_id, "revisionId": None, "document": None}
        row = self.control[REVISIONS].find_one({"templateId": asset["templateId"], "revisionId": asset["latestRevisionId"]})
        if not row:
            fail("Package revision is unavailable.", 503)
        return {"siteId": site_id, "revisionId": row["revisionId"], "document": row["payload"]["document"], "savedAt": row["createdAt"].isoformat(), "checksum": row["checksum"]}

    def save(self, site_id, document, expected, request_key):
        validate_document(document)
        document = portable_json(document)
        identity = self.identity(site_id)
        digest = hashlib.sha256(f"{self.tenant_id}:{site_id}:{request_key}".encode()).hexdigest()
        revision_id = f"tplrev_{digest}"
        payload = {"kind": "kalp.website-package", "schemaVersion": 1, "renderer": PROFILE, "document": document, "calibration": "sample-preview", "publishable": False}
        checksum = canonical_checksum(payload)
        existing = self.control[REVISIONS].find_one({"revisionId": revision_id})
        if existing and existing["checksum"] != checksum:
            fail("Request key was used for a different package.", 409)
        asset = self.control[TEMPLATES].find_one(identity)
        if asset and asset.get("latestRevisionId") == revision_id:
            return self.current(site_id)
        if (asset or {}).get("latestRevisionId") != expected:
            fail("This package changed elsewhere. Load the latest version before saving.", 409)
        if not asset:
            asset = {**identity, "templateId": f"tpl_{hashlib.sha256(f'{self.tenant_id}:{site_id}'.encode()).hexdigest()}",
                     "name": f"{document['pages']['home']['brand']['name']} design package", "summary": "Portable Atelier design; calibration required before publication.",
                     "category": "website", "tags": ["theme-creator", "atelier"], "keywords": [], "verticals": ["commerce"], "visibility": "tenant", "customizationScope": "full",
                     "latestRevisionId": None, "latestVersion": None, "latestStatus": "draft", "createdAt": datetime.now(UTC), "createdBy": self.session.user_id}
            try:
                self.control[TEMPLATES].insert_one(deepcopy(asset))
            except DuplicateKeyError:
                fail("A package was concurrently created. Load its current revision.", 409)
        revision = {"revisionId": revision_id, "templateId": asset["templateId"], "version": f"0.1.0-{digest[:20]}", "status": "draft", "changeSummary": "Theme Creator draft", "payload": payload,
                    "preview": {"renderer": PROFILE, "publishable": False}, "kcpRelease": None, "checksum": checksum, "createdAt": datetime.now(UTC), "createdBy": self.session.user_id,
                    "expectedParentRevision": expected}
        if not existing:
            try:
                self.control[REVISIONS].insert_one(deepcopy(revision))
            except DuplicateKeyError:
                stored = self.control[REVISIONS].find_one({"revisionId": revision_id})
                if not stored or stored["checksum"] != checksum:
                    fail("Conflicting package revision.", 409)
        # Tokens use the existing tenant KCP store. This is an inactive token revision, not a site release.
        token = {"tokenRevision": f"tokens_{digest}", "scope": "tenant", "tokens": theme_tokens(document)}
        token["checksum"] = canonical_checksum(token)
        ImmutableKcpRepository(self.tenant, collection_name="studio_theme_revisions", record_type="TokenSet", id_field="tokenRevision", tenant_id=self.tenant_id).create(token)
        result = self.control[TEMPLATES].update_one({**identity, "latestRevisionId": expected}, {"$set": {"latestRevisionId": revision_id, "latestVersion": revision["version"], "latestStatus": "draft", "updatedAt": datetime.now(UTC)}})
        if not result.matched_count:
            if self.current(site_id)["revisionId"] == revision_id:
                return self.current(site_id)
            fail("Another save won. Your browser draft is still available.", 409)
        return self.current(site_id)

    def export(self, site_id, revision_id, mode):
        asset = self.control[TEMPLATES].find_one(self.identity(site_id))
        row = self.control[REVISIONS].find_one({"templateId": (asset or {}).get("templateId"), "revisionId": revision_id}) if asset else None
        if not row:
            fail("Package revision not found in this business.", 404)
        document = row["payload"]["document"]
        package = {"kind": "kalp.theme-package" if mode == "theme" else "kalp.project-package", "schemaVersion": 1, "renderer": PROFILE,
                   "name": asset["name"], "source": {"siteId": site_id, "revisionId": revision_id}, "tokens": theme_tokens(document)}
        if mode == "project":
            package.update(document=document, features=CONTRACT["features"], calibration="required", runtime={"profile": PROFILE, "sourceIncluded": False})
        package = portable_json(package)
        package["checksum"] = canonical_checksum(package)
        return package

    def plan(self, site_id, expected, package):
        try:
            if len(json.dumps(package, allow_nan=False).encode()) > 3_000_000:
                fail("Choose a package manifest smaller than 3 MB.")
        except (TypeError, ValueError):
            fail("The package has unsupported values.")
        # File paths are manifest metadata, never Mongo field names or executable input.
        inventory = package.get("files", {})
        if not isinstance(inventory, dict) or len(inventory) > 2000:
            fail("Invalid source inventory.")
        for name, checksum in inventory.items():
            if not isinstance(name, str) or len(name) > 300 or re.search(r"[\x00-\x20\\:]", name) or name.startswith("/") or any(part in {"", ".", ".."} or part.startswith(".env") for part in name.split("/")):
                fail("Invalid source inventory path.")
            if not isinstance(checksum, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", checksum):
                fail("Invalid source inventory checksum.")
        bounded({key: value for key, value in package.items() if key != "files"})
        package = portable_json(package)
        current = self.current(site_id)
        if current["revisionId"] != expected or not current["document"]:
            fail("Save or load the current target package before importing.", 409)
        renderer = package.get("renderer")
        if renderer not in CONTRACT["rendererAliases"] or package.get("schemaVersion") != 1:
            fail("This package needs a compatible renderer adapter.")
        kind = package.get("kind")
        if not isinstance(kind, str) or kind not in {"kalp.theme-package", "kalp.project-package", "storefront-theme"}:
            fail("Choose a theme or project package.")
        if kind.startswith("kalp.") and package.get("checksum") != canonical_checksum(package, exclude_fields=("checksum",)):
            fail("Package checksum does not match its contents.")
        next_document = deepcopy(current["document"])
        tokens = validate_tokens(package.get("tokens"))
        if kind == "kalp.project-package":
            next_document = deepcopy(validate_document(package.get("document", {})))
            if tokens != theme_tokens(next_document):
                fail("Project tokens disagree with its document.")
        else:
            for group, values in tokens.items():
                for key, value in values.items():
                    if (group, key) != ("appearance", "imageSet"):
                        next_document["public_theme"][group][key] = value
        validate_document(next_document)
        changes = [f"{g}.{k}" for g, rules in CONTRACT["tokens"].items() for k in rules if next_document["public_theme"][g][k] != current["document"]["public_theme"][g][k]]
        plan = {"planId": f"import_{uuid4().hex}", "tenantId": self.tenant_id, "actorId": self.session.user_id, "siteId": site_id, "expectedRevisionId": expected,
                "document": next_document, "changedTokens": changes, "contentChanged": next_document["pages"] != current["document"]["pages"], "mediaChanged": next_document["media"] != current["document"]["media"], "mode": "project" if kind == "kalp.project-package" else "theme", "expiresAt": datetime.now(UTC) + timedelta(minutes=30)}
        plan["checksum"] = canonical_checksum({k: v for k, v in plan.items() if k != "expiresAt"})
        self.tenant[PLANS].insert_one(deepcopy(plan))
        return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in plan.items() if k not in {"document", "tenantId", "actorId"}}

    def apply(self, plan_id, checksum, request_key):
        plan = self.tenant[PLANS].find_one({"planId": plan_id, "tenantId": self.tenant_id, "actorId": self.session.user_id})
        if not plan:
            fail("Import plan not found.", 404)
        if plan["checksum"] != checksum or plan["expiresAt"].replace(tzinfo=UTC) <= datetime.now(UTC):
            fail("This import plan expired or changed. Preview the import again.", 409)
        return self.save(plan["siteId"], plan["document"], plan["expectedRevisionId"], request_key)
