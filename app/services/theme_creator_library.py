"""Portable theme discovery and tenant-owned variations in Template Library."""
from copy import deepcopy
from datetime import UTC, datetime
import hashlib

from app.repositories.template_library import TEMPLATES, REVISIONS
from app.services.kcp_canonical import canonical_checksum
from app.services.theme_creator import BASELINE, CONTRACT, PROFILE, bounded, fail, portable_json, scope, theme_tokens, validate_document, validate_tokens


def visible(session):
    branches = [{"authorityScope": "platform", "visibility": "shared"}]
    if session.tenant_id and session.tenant_id != "platform_control":
        branches.append({"authorityScope": "tenant", "visibility": "tenant", "tenantId": str(session.tenant_id)})
    return {"artifactType": "website_package", "$or": branches}


def item(asset, revision):
    return {"templateId": asset["templateId"], "name": asset["name"], "revisionId": revision["revisionId"],
            "status": revision["status"], "scope": "shared" if asset["authorityScope"] == "platform" else "business",
            "version": revision["version"], "verticals": asset.get("verticals", ["commerce"]), "savedAt": revision["createdAt"].isoformat(), "checksum": revision["payload"]["checksum"],
            "package": revision["payload"], "sourceRevisionId": revision["payload"].get("source", {}).get("revisionId")}


def catalog(control, session):
    items = []
    for asset in control[TEMPLATES].find(visible(session)).sort("updatedAt", -1).limit(100):
        query = {"templateId": asset["templateId"], "revisionId": asset.get("latestRevisionId"), "payload.kind": "kalp.theme-package"}
        query["status"] = "approved" if asset["authorityScope"] == "platform" else {"$in": ["draft", "review", "approved"]}
        revision = control[REVISIONS].find_one(query)
        if revision:
            items.append(item(asset, revision))
    return {"items": items, "source": "template-library", "checkedAt": datetime.now(UTC).isoformat(),
            "context": {"tenantSlug": getattr(session, "tenant_slug", None), "tenantId": session.tenant_id,
                        "canCreateVariations": bool(session.tenant_id and session.tenant_id != "platform_control" and session.tenant_db_name)}}


def create_variation(control, session, name, source_revision_id, overrides, request_key, verticals=None):
    tenant_id = scope(session)
    name = name.strip()
    verticals = sorted(set(verticals or ['commerce']))
    if not set(verticals) <= {'cms', 'commerce', 'hotel', 'travel'}:
        fail('Choose registered verticals for this theme.')
    if not name or len(name) > 100:
        fail("Give the theme a name of 1–100 characters.")
    bounded(overrides)
    validate_tokens(overrides)
    source = control[REVISIONS].find_one({"revisionId": source_revision_id, "payload.kind": "kalp.theme-package"})
    asset = control[TEMPLATES].find_one({"templateId": source["templateId"], **visible(session)}) if source else None
    if not asset or source["status"] not in ({"approved"} if asset["authorityScope"] == "platform" else {"draft", "review", "approved"}):
        fail("Source theme is not available to this business.", 404)
    if source["payload"].get("renderer") not in CONTRACT["rendererAliases"]:
        fail("Source theme requires a compatible renderer adapter.")
    validate_tokens(source["payload"].get("tokens"))
    design = deepcopy(BASELINE)
    for tokens in (source["payload"]["tokens"], overrides):
        for group, values in tokens.items():
            design["public_theme"][group].update(values)
    validate_document(design)
    payload = portable_json({"kind": "kalp.theme-package", "schemaVersion": 1, "renderer": PROFILE, "name": name,
        "tokens": theme_tokens(design), "verticals": verticals, "source": {"templateId": asset["templateId"], "revisionId": source_revision_id, "kind": "theme-variation"}})
    payload["checksum"] = canonical_checksum(payload)
    digest = hashlib.sha256(f"theme-variation:{tenant_id}:{request_key}".encode()).hexdigest()
    template_id, revision_id = f"tpl_{digest}", f"tplrev_{digest}"
    existing = control[REVISIONS].find_one({"revisionId": revision_id})
    if existing and existing["payload"]["checksum"] != payload["checksum"]:
        fail("Request key was used for another theme variation.", 409)
    now = datetime.now(UTC)
    destination = {"templateId": template_id, "key": f"theme-variation.{digest}", "authorityScope": "tenant", "tenantId": tenant_id,
        "visibility": "tenant", "artifactType": "website_package", "category": "website", "name": name,
        "summary": f"Variation of {asset['name']}", "tags": ["theme-creator", "variation"], "keywords": [], "verticals": verticals,
        "customizationScope": "full", "latestRevisionId": None, "latestVersion": None, "latestStatus": "draft", "createdAt": now, "createdBy": session.user_id}
    revision = {"templateId": template_id, "revisionId": revision_id, "version": "1.0.0", "status": "draft", "changeSummary": "New theme variation",
        "payload": payload, "checksum": canonical_checksum(payload), "kcpRelease": None, "preview": {"renderer": PROFILE, "publishable": False}, "createdAt": now, "createdBy": session.user_id}
    control[TEMPLATES].update_one({"templateId": template_id}, {"$setOnInsert": destination}, upsert=True)
    control[REVISIONS].update_one({"revisionId": revision_id}, {"$setOnInsert": revision}, upsert=True)
    stored = control[REVISIONS].find_one({"revisionId": revision_id})
    if stored["payload"]["checksum"] != payload["checksum"]:
        fail("Conflicting theme variation.", 409)
    control[TEMPLATES].update_one({"templateId": template_id, "latestRevisionId": None}, {"$set": {"latestRevisionId": revision_id, "latestVersion": "1.0.0", "latestStatus": "draft", "updatedAt": now}})
    return item(control[TEMPLATES].find_one({"templateId": template_id}), stored)
