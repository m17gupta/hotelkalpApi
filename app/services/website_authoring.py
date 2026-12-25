"""Authenticated, non-publishing Website Studio use cases."""
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
import json

from app.core.business_scope import active_business
from app.db.models import BusinessAllocationModel
from app.db.mongo import get_runtime_mongo_database
from app.repositories.website_sources import WebsiteSources
from app.services import capability_policy, cms_features
from app.services.capabilities import enabled_verticals
from app.services.hookups import HookupError, resolve_public_images
from app.services.theme_creator import fail
from app.services.vertical_website_starters import CONFIG, item, page, starter, starter_catalog
from app.services.vertical_websites import VerticalWebsiteService, validate_url, validate_website

# References to the owning module, feature and permission. This table cannot grant access.
SOURCES = {
    "real-estate": ("real_estate.properties", "real_estate.properties.listings", "real_estate.resources.read"),
    "hotel": ("hotel.properties", "hotel.properties.room_types", "hotel.properties.read"),
    "travel": ("travel.packages", "travel.packages.packages", "travel.packages.read"),
    "commerce": ("commerce.catalog", "commerce.catalog.products", "commerce.catalog.read"),
    "rental": ("rental.fleet", "rental.fleet.vehicles", "rental.fleet.read"),
    "portfolio": ("cms.workspace", "cms.projects", "publishing.pages.read"),
    "professional-services": ("appointments.workspace", "appointments.booking", "appointments.read"),
}


class WebsiteAuthoring:
    def __init__(self, db, settings, session, *, write=False):
        self.db, self.session = db, session
        self.tenant = active_business(db, session, "templates.read")
        if write and "templates.manage" not in session.permissions:
            fail("Website editing is restricted.", 403)
        self.policy = capability_policy.require_tenant_capability(db, session, "website")
        self.allocation = db.get(BusinessAllocationModel, self.tenant.id)
        if not self.enabled("cms.workspace", "cms.website"):
            fail("Website CMS is unavailable for this business.", 403)
        self.packs = enabled_verticals(self.tenant.vertical_packs) & set(self.allocation.assigned_packs_json or [])
        self.primary = self.allocation.primary_vertical
        self.modules, self.features, blueprint = capability_policy.read_business_controls(
            self.tenant.id, self.tenant.slug, self.tenant.mongo_db_name)
        self.preferences = cms_features.preferences(blueprint)
        runtime = get_runtime_mongo_database(settings, database_name=self.tenant.mongo_db_name)
        self.sources = WebsiteSources(runtime, self.tenant)
        self.sites = VerticalWebsiteService(get_runtime_mongo_database(settings), session)

    def enabled(self, module, feature, grant=None):
        return bool(self.allocation and (self.allocation.modules_json or {}).get(module) is True
                    and (self.allocation.features_json or {}).get(feature) is True
                    and (not grant or grant in self.session.permissions))

    def eligible(self, key):
        vertical = CONFIG[key]["verticals"][0]
        return vertical == self.primary and vertical in self.packs

    def can_read(self, key):
        if not self.eligible(key) or not self.enabled(*SOURCES[key]):
            return False
        # Observe the same live Blueprint ceilings as the domain read routes.
        if key == "commerce":
            return "commerce.catalog" in self.policy["codes"] and (
                self.modules is None or bool({"commerce", "ecommerce", "catalog"}.intersection(self.modules)))
        if key == "rental":
            return self.modules is None or bool({"rental", "rental.fleet"}.intersection(self.modules))
        if key == "travel":
            return ((self.modules is None or "travel" in self.modules) and
                    (self.features is None or "travel-packages" in self.features))
        if key == "real-estate":
            from app.core.real_estate_access import resource_enabled
            return resource_enabled("properties", self.modules, self.allocation)
        return True

    def forms(self, ids=None):
        if not self.enabled("cms.workspace", "cms.forms", "forms.read") or not self.preferences["forms"]:
            return []
        return self.sources.forms(ids)

    def images(self, identities):
        if not identities:
            return {}
        if len(identities) > 100 or not self.enabled("media.workspace", "media.assets", "media.assets.read"):
            fail("Media selection unavailable.", 403)
        try:
            images, rows = resolve_public_images(identities, self.sources.database)
        except HookupError:
            fail("Select available business images.")
        for image in images.values():
            validate_url(image["url"], image=True)
        for row in rows.values():
            if any(row.get(k) not in (None, expected) for k, expected in (
                ("tenantId", self.tenant.id), ("tenant_id", self.tenant.id),
                ("tenantSlug", self.tenant.slug), ("tenant_slug", self.tenant.slug),
            )):
                fail("Select available business images.")
        return images

    def catalog(self, rooms=()):
        documents = {}
        forms = self.forms()
        form_ids = [form["id"] for form in forms]
        for key in CONFIG:
            if not self.eligible(key):
                continue
            listing, rows = False, []
            if self.can_read(key):
                if key == "real-estate":
                    listing = bool(self.sources.properties()[0])
                elif key == "professional-services":
                    from app.modules.appointments.application import workspace
                    config = workspace.settings(self.db, self.tenant)
                    if config["revision"]:
                        rows = [(s["id"], s["name"]) for s in config["config"]["services"] if s["active"]][:24]
                elif key == "hotel":
                    rows = rooms
                else:
                    rows = self.sources.listings(key)
            items = [item("entry-"+sha256(str(i).encode()).hexdigest()[:20], name[:160],
                          label="Contact" if form_ids else "Home", href="/contact" if form_ids else "/")
                     for i, name in rows]
            documents[key] = starter(key, name=self.tenant.display_name, listing=listing or bool(items),
                                     contact=bool(form_ids), items=items)
        return {**starter_catalog(documents), "formIds": form_ids, "forms": forms, "businessId": self.tenant.id,
                "contractVersion": "website.drafts.v1", "publishable": False,
                "presentations": ["cards", "rows", "compact"]}

    def check_write(self, payload):
        doc = validate_website(payload.document.model_dump(mode="json"))
        old = self.sites.read(payload.siteId, payload.expectedRevisionId)["package"]["document"] if payload.expectedRevisionId else None
        if old:
            preserve_optional_fields(payload.document, old)
            doc = validate_website(payload.document.model_dump(mode="json"))
        key = doc["starterKey"]
        if not old and not self.eligible(key):
            fail("Choose the selected business's starter.", 403)
        blocks = [s for p in doc["pages"] for s in p["sections"]]
        form_ids = {(s.get("references") or {}).get("formId") for s in blocks} - {None}
        if form_ids and (len(form_ids) > 20 or {f["id"] for f in self.forms(form_ids)} != form_ids):
            fail("Choose an available form in this business.", 403)
        media = [b for s in blocks for b in [s, *s["items"]] if b.get("mediaId")]
        images = self.images({b["mediaId"] for b in media})
        if any(b["image"] != images[b["mediaId"]]["url"] for b in media):
            fail("Reload the selected media before saving.")
        # Preserve inactive legacy flags on edits. They never activate a module.
        for feature, requested in doc["features"].items():
            if not requested or (old or {}).get("features", {}).get(feature):
                continue
            if feature == "enquiries" and form_ids:
                continue
            if feature == CONFIG[key]["feature"] and key in {"real-estate", "travel", "portfolio", "rental", "professional-services"} and self.can_read(key):
                continue
            fail("The requested connection is unavailable.", 403)
        return doc

    def preview(self, site_id):
        if not self.can_read("real-estate"):
            fail("Property preview unavailable.", 403)
        saved = self.sites.read(site_id)
        doc = deepcopy(saved["package"]["document"])
        if doc["starterKey"] != "real-estate":
            fail("Choose a Real Estate website.", 404)
        for page_doc in doc["pages"]:
            page_doc["sections"] = [s for s in page_doc["sections"] if s["enabled"]]
        sections = [s for p in doc["pages"] for s in p["sections"]]
        media = [block for section in sections for block in [section, *section["items"]] if block.get("mediaId")]
        images = self.images({block["mediaId"] for block in media})
        for block in media:
            block["image"] = images[block["mediaId"]]["url"]
        forms = {(s.get("references") or {}).get("formId") for s in sections} - {None}
        permitted = [f["id"] for f in self.forms(forms)] if forms else []
        for section in sections:
            if (section.get("references") or {}).get("formId") not in permitted:
                section["references"] = None
        rows, total = self.sources.properties() if any(s["id"] in {"properties", "featured-properties"} for s in sections) else ([], 0)
        properties, bindings = [], {}
        paths = {p["slug"] for p in doc["pages"]}
        ids = {p["id"] for p in doc["pages"]}
        media_ids = [property_images(row) for row in rows]
        asset_ids = {identity for ids_for_row in media_ids for identity in ids_for_row}
        assets = self.images(asset_ids) if self.enabled("media.workspace", "media.assets", "media.assets.read") else {}
        for row, row_ids in zip(rows, media_ids):
            prop = property_view(row)
            prop["images"] = [assets[identity]["url"] for identity in row_ids if identity in assets]
            identity = "property-" + sha256(prop["id"].encode()).hexdigest()[:20]
            if identity in ids or "/properties/"+identity in paths:
                continue
            detail = page(identity, prop["title"][:120], prop["description"][:300], [])
            detail["slug"] = "/properties/" + identity
            doc["pages"].append(detail)
            properties.append(prop)
            bindings[identity] = prop["id"]
        result = {
            "contractVersion": "kalp.private-real-estate-view/1", "visibility": "authenticated-draft",
            "publishable": False, "businessId": self.tenant.id, "loadedAt": datetime.now(UTC).isoformat(),
            "site": {k: saved[k] for k in ("siteId", "revisionId", "checksum")},
            "document": doc, "properties": properties, "totalProperties": total,
            "propertyPages": bindings, "forms": [{"id": i} for i in permitted],
            "seo": {"index": False, "canonical": None, "structuredData": []},
        }
        if len(json.dumps(result).encode()) > 1_950_000:
            fail("Preview too large. Reduce this website's content.", 409)
        return result


def property_images(row):
    ids = []
    for entry in (row.get("media") or [])[:100]:
        if isinstance(entry, dict):
            value = entry.get("mediaId") or entry.get("media_id")
            if isinstance(value, str) and value and value not in ids:
                ids.append(value)
    return ids


def preserve_optional_fields(document, previous):
    """Omission by an older client keeps added fields. Explicit null clears a binding."""
    pages = {p["id"]: p for p in previous["pages"]}
    for page_model in document.pages:
        old = {s["id"]: s for s in pages.get(page_model.id, {}).get("sections", [])}
        for section in page_model.sections:
            before = old.get(section.id)
            if not before or section.type != before["type"]:
                continue
            if "presentation" not in section.model_fields_set:
                section.presentation = before.get("presentation")
            items = {item["id"]: item for item in before["items"]}
            for block, original in [(section, before), *((i, items.get(i.id)) for i in section.items)]:
                if original and "mediaId" not in block.model_fields_set and block.image == original.get("image"):
                    block.mediaId = original.get("mediaId")


def property_view(row):
    location = row.get("location") or {}
    updated = row.get("updatedAt")
    return {
        "id": str(row["_id"]), "title": row["title"][:255], "description": str(row.get("description") or "")[:10000],
        "status": "active", "propertyType": row.get("property_type"), "transactionType": row["transaction_type"],
        "locality": ", ".join(location[k] for k in ("locality", "city") if isinstance(location.get(k), str)),
        "priceMinor": row.get("listed_price_minor"), "currency": row.get("currency"),
        "area": row.get("area_value"), "areaUnit": row.get("area_unit"),
        "bedrooms": row.get("bedrooms"), "bathrooms": row.get("bathrooms"),
        "category": row.get("category"), "projectName": row.get("project_name"), "developerName": row.get("developer_name"),
        "possessionStatus": row.get("possession_status"), "reraRegistered": row.get("rera_registered") is True,
        "reraId": row.get("rera_id") if row.get("rera_registered") is True else None,
        "updatedAt": updated.isoformat() if isinstance(updated, datetime) else "",
        "amenities": [v[:100] for v in (row.get("amenities") or [])[:100] if isinstance(v, str)], "images": [],
    }
