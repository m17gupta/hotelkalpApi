"""Public business facts for Hookup. No writes, unpublished pages or guest data."""
import re
from urllib.parse import parse_qsl, urlsplit

from app.services.business_presence import public_url
from app.services.business_categories import category_for

SOCIAL = {"instagram": "Instagram", "facebook": "Facebook", "linkedin": "LinkedIn",
          "youtube": "YouTube", "whatsapp": "WhatsApp", "twitter": "X", "x": "X"}
LINKS = {
    "booking": ("Book a stay", "booking"),
    "rooms": ("View rooms", "catalog"),
    "gallery": ("View gallery", "action"),
    "appointment": ("Book an appointment", "booking"),
    "visit": ("Schedule a visit", "booking"),
    "properties": ("View properties", "catalog"),
    "catalog": ("Explore services", "catalog"),
    "enquiry": ("Send an enquiry", "action"),
}
PAGE_KEYS = {"booking": ("book", "booking", "book-a-stay"), "rooms": ("rooms", "room-types"),
             "gallery": ("gallery",), "appointment": ("appointments", "book-appointment"),
             "properties": ("properties",), "visit": ("site-visit", "schedule-visit"),
             "catalog": ("services", "catalog"), "enquiry": ("contact", "enquiry")}


def clock(value):
    return value if isinstance(value, str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) else None


def safe_destination(raw):
    url = public_url(raw)
    if not url or "\\" in url or any(c.isspace() for c in url):
        return ""
    parsed = urlsplit(url)
    if any(re.search(r"token|password|signature|credential|key|secret|auth|^sig$", k, re.I)
           for part in (parsed.query, parsed.fragment) for k, _ in parse_qsl(part, keep_blank_values=True)):
        return ""
    return url


def social_links(business):
    brand = business.get("brand") or {}
    for source in (brand, business, business.get("contact") or {}):
        links = source.get("socialMedia") or source.get("socialLinks") or []
        if isinstance(links, dict):
            links = [{"platform": key, "url": value} for key, value in links.items()]
        if not isinstance(links, list):
            continue
        for item in links:
            if (not isinstance(item, dict) or item.get("public") is not True
                    or any(item.get(k) is False for k in ("active", "enabled"))):
                continue
            key = str(item.get("platform") or item.get("name") or item.get("type") or "").lower()
            if key in SOCIAL:
                yield key, SOCIAL[key], safe_destination(item.get("url") or item.get("link"))


def details(database, tenant, vertical, content, allocation):
    if database is None or content.get("profileSource") != "business":
        return {}
    document = database["business_blueprints_v2"].find_one({"tenant.id": str(tenant.id)}) or {}
    business = document.get("business") or {}
    contact = business.get("contact") or {}
    category = category_for(tenant.business_type or business.get("businessType"))
    hotel = vertical in ("hotel", "hotels")
    estate = vertical in ("real_estate", "real-estate")
    modules = (allocation.modules_json or {}) if allocation else {}
    features = (allocation.features_json or {}) if allocation else {}
    site = modules.get("cms.workspace") is True and features.get("cms.website") is True
    result = {"businessType": "Hotel" if hotel else "Real Estate" if estate else (category or {}).get("label")}
    prop = {}
    if hotel and modules.get("hotel.properties") is True:
        hotels = database["hotel_settings"]
        prop = hotels.find_one({"_id":"business"}) or hotels.find_one({"_property_id":{"$exists":False}}, sort=[("createdAt",1),("_id",1)]) or {}
        stars = str(prop.get("starRating") or prop.get("star_rating") or "")
        result.update(stars=int(stars) if re.fullmatch("[1-5]",stars) else None,
                      checkIn=clock(prop.get("checkInTime") or prop.get("check_in_time")),
                      checkOut=clock(prop.get("checkOutTime") or prop.get("check_out_time")))
    if not hotel:
        hours = business.get("openingHours") or {}
        if isinstance(hours, dict):
            result.update(opens=clock(hours.get("open") or business.get("openTime")),
                          closes=clock(hours.get("close") or business.get("closeTime")))
    website = safe_destination(contact.get("website") or business.get("website") or prop.get("website"))
    origin = ""
    if website and site:
        parsed = urlsplit(website)
        origin = f"https://{parsed.netloc}"
    actions = []
    used = {item["url"] for item in content["actions"]}
    used_ids = {item["id"] for item in content["actions"]+content["catalog"]}

    def add(key, label, url, kind="action"):
        identity = "auto-" + key
        if not url or url in used or identity in used_ids:
            return
        actions.append({"id":identity, "kind":kind, "url":url, "label":label})
        used.add(url)
        used_ids.add(identity)

    keys = ["booking","rooms","gallery"] if hotel else ["properties","visit","gallery","enquiry"] if estate else ["appointment","catalog","gallery","enquiry"]
    gates = {
        "booking": ("hotel.reservations", "hotel.reservations.availability"),
        "rooms": ("hotel.properties", "hotel.properties.room_types"),
        "appointment": ("appointments.workspace", "appointments.booking"),
        "properties": ("real_estate.properties", "real_estate.properties.listings"),
        "visit": ("real_estate.crm", "real_estate.crm.visits"),
        "gallery": ("media.workspace", "media.assets"),
        "enquiry": ("cms.workspace", "cms.forms"),
        "catalog": ("cms.workspace", "cms.projects"),
    }
    for key in keys:
        module, feature = gates[key]
        if not origin or modules.get(module) is not True or features.get(feature) is not True:
            continue
        label, kind = LINKS[key]
        page = database["site_pages"].find_one({"tenant_slug":tenant.slug,
            "document_key":{"$in":list(PAGE_KEYS[key])}, "status":{"$in":["published","live","changed"]},
            "isPublished":True, "publishedRevisionId":{"$type":"string"}, "pageId":{"$type":"string"}})
        if not page or not page.get("publishedRevisionId") or not page.get("pageId"):
            continue
        revision = database["cms_page_revisions"].find_one({
            "tenantId": str(tenant.id), "pageSlug": page["document_key"], "pageId": page["pageId"],
            "revisionId": page["publishedRevisionId"], "state": "published", "operation": "transition_published",
        }, {"_id": 1})
        if revision:
            add(key, label, origin + "/" + page["document_key"], kind)
    if origin and modules.get("map.workspace") is True and features.get("map.nearby") is True:
        from app.services.business_map_pages import published
        data = (database["business_maps"].find_one({"_id":tenant.id},{"public":1}) or {}).get("public") or {}
        flags = data.get("features") or {}
        if flags.get("nearby") is True and data.get("places"):
            page = published(database, tenant, "nearby")
            if page and re.fullmatch(r"[a-z0-9-]+",page["slug"]):
                three = features.get("map.3d") is True and flags.get("3d") is True
                add("nearby", "Nearby places · 3D map" if three else "Nearby places", origin+"/"+page["slug"], "map")
    for key, label, url in social_links(business):
        add(key, label, url, key if key in {"instagram","facebook","youtube","whatsapp"} else "action")
    result["links"] = actions
    return {key:value for key,value in result.items() if value}
