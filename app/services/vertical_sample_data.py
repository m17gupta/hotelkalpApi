"""Versioned, idempotent sample data packs for Admin calibration.

These packs are explicit non-production evidence. They populate registered
tenant runtime databases without becoming live customer, order, booking or
publication truth.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from bson import ObjectId
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import UserModel
from app.db.mongo import get_runtime_mongo_database
from app.repositories import platform as platform_repository
from app.services.errors import NotFoundError, ValidationError


SAMPLE_DATASET_VERSION = "vertical-sample-data/1.0.0"

DOMAIN_REGISTRY: dict[str, list[dict[str, Any]]] = {
    "cms": [
        {"key": "pages", "label": "Pages", "collection": "site_pages", "adminPath": "/cms/pages"},
        {"key": "menus", "label": "Menus", "collection": "cms_menus", "adminPath": "/cms/menus"},
        {"key": "header", "label": "Header", "collection": "cms_header", "adminPath": "/cms/header"},
        {"key": "footer", "label": "Footer", "collection": "cms_footer", "adminPath": "/cms/footer"},
        {"key": "blogs", "label": "Blogs", "collection": "cms_blogs", "adminPath": "/cms/blogs"},
        {"key": "testimonials", "label": "Testimonials", "collection": "cms_testimonials", "adminPath": "/cms/testimonials"},
        {"key": "projects", "label": "Projects", "collection": "cms_projects", "adminPath": "/cms/projects"},
        {"key": "forms", "label": "Forms", "collection": "forms", "adminPath": "/forms"},
    ],
    "business": [
        {"key": "profile", "label": "Business profile", "collection": "discovery_profiles", "adminPath": "/branding/business-details"},
        {"key": "services", "label": "Services", "collection": "business_services", "adminPath": "/catalog/offerings"},
        {"key": "portfolio", "label": "Portfolio", "collection": "cms_projects", "adminPath": "/cms/projects"},
        {"key": "contacts", "label": "Business contacts", "collection": "business_contacts", "adminPath": "/branding/emails-contact"},
        {
            "key": "crm",
            "label": "Business CRM",
            "collection": "business_crm_contacts",
            "adminPath": "/business/crm",
        },
    ],
    "commerce": [
        {"key": "categories", "label": "Categories", "collection": "commerce_categories", "adminPath": "/catalog/categories"},
        {"key": "attributes", "label": "Attributes", "collection": "commerce_attribute_definitions", "adminPath": "/catalog/attributes"},
        {"key": "products", "label": "Products", "collection": "commerce_products", "adminPath": "/catalog/product"},
        {"key": "warehouses", "label": "Warehouses", "collection": "commerce_warehouses", "adminPath": "/commerce/warehouse"},
        {"key": "orders", "label": "Orders", "collection": "commerce_orders", "adminPath": "/commerce/orders"},
        {"key": "customers", "label": "Customers", "collection": "users", "authority": "postgresql", "adminPath": "/commerce/customers"},
        {"key": "coupons", "label": "Coupons", "collection": "commerce_coupons", "adminPath": "/commerce/coupons"},
        {"key": "payments", "label": "Payment providers", "collection": "commerce_payment_intents", "adminPath": "/commerce/payment-providers"},
        {"key": "shipping", "label": "Shipping", "collection": "commerce_shipping_rate_quotes", "adminPath": "/commerce/shipping-regions"},
        {"key": "returns", "label": "Returns", "collection": "commerce_returns", "adminPath": "/commerce/fulfillment?view=returns"},
        {"key": "fulfillment", "label": "Fulfillment", "collection": "commerce_fulfillments", "adminPath": "/commerce/fulfillment"},
    ],
    "hotel": [
        {"key": "room-types", "label": "Room types", "collection": "hotel_room_types", "adminPath": "/travel/hotel-management/rooms"},
        {"key": "rooms", "label": "Rooms", "collection": "hotel_rooms", "adminPath": "/travel/hotel-management/rooms"},
        {"key": "guests", "label": "Guests", "collection": "hotel_guest_profiles", "adminPath": "/travel/hotel-management/customers"},
        {"key": "bookings", "label": "Bookings", "collection": "hotel_reservations", "adminPath": "/travel/hotel-management/bookings"},
        {"key": "stays", "label": "Stays", "collection": "hotel_stays", "adminPath": "/travel/hotel-management/checkin"},
        {"key": "housekeeping", "label": "Housekeeping", "collection": "hotel_housekeeping_tasks", "adminPath": "/travel/hotel-management/housekeeping"},
        {"key": "maintenance", "label": "Maintenance", "collection": "hotel_maintenance_tickets", "adminPath": "/travel/hotel-management/maintenance"},
        {"key": "staff", "label": "Staff", "collection": "hotel_staff_members", "adminPath": "/travel/hotel-management/staff"},
        {"key": "folios", "label": "Folios & billing", "collection": "hotel_folios", "adminPath": "/travel/hotel-management/billing"},
        {"key": "night-audit", "label": "Night audit", "collection": "hotel_night_audits", "adminPath": "/travel/hotel-management/reports"},
    ],
    "travel": [
        {"key": "packages", "label": "Packages", "collection": "travel_packages", "adminPath": "/travel/packages"},
        {"key": "itineraries", "label": "Itineraries", "collection": "travel_itinerary_days", "adminPath": "/travel/packages"},
        {"key": "departures", "label": "Departures", "collection": "travel_departures", "adminPath": "/travel/departures"},
        {"key": "leads", "label": "Leads", "collection": "travel_leads", "adminPath": "/travel/leads"},
        {"key": "customers", "label": "Customers", "collection": "users", "authority": "postgresql", "adminPath": "/travel/customers"},
        {"key": "activities", "label": "Activities", "collection": "travel_activities", "adminPath": "/travel/catalog/activities"},
        {"key": "transfers", "label": "Transfers", "collection": "travel_transfers", "adminPath": "/travel/catalog/transfers"},
    ],
}


def _object_id(key: str) -> ObjectId:
    return ObjectId(uuid5(NAMESPACE_URL, key).hex[:24])


def _record(
    scope_slug: str,
    pack: str,
    collection: str,
    stable_key: str,
    **payload: Any,
) -> dict[str, Any]:
    sample_key = (
        f"{SAMPLE_DATASET_VERSION}:{scope_slug}:{pack}:{collection}:{stable_key}"
    )
    now = datetime.now(UTC)
    return {
        "_id": _object_id(sample_key),
        "sampleKey": sample_key,
        "sampleData": True,
        "sampleDatasetVersion": SAMPLE_DATASET_VERSION,
        "tenantSlug": scope_slug,
        # Runtime CMS collections enforce this canonical identity pair. Keep
        # the camel-case tenant field for existing Admin consumers, but never
        # rely on it for database uniqueness or idempotent writes.
        "tenant_slug": scope_slug,
        "document_key": stable_key,
        "status": payload.pop("status", "draft"),
        "createdAt": now,
        "updatedAt": now,
        **payload,
    }


def _cms_records(slug: str, name: str) -> dict[str, list[dict[str, Any]]]:
    pages = [
        _record(
            slug,
            "cms",
            "site_pages",
            key,
            document_key=key,
            slug=key,
            route="/" if key == "home" else f"/{key}",
            title={"en": title},
            pageStatus="draft",
            isPublished=False,
            schemaVersion="2.0.0",
            templateFamily="kalp-starter",
            templateVersion="1.0.0",
            content=[],
        )
        for key, title in (
            ("home", f"{name} Home"),
            ("about", f"About {name}"),
            ("services", "Services"),
            ("contact", "Contact"),
            ("privacy", "Privacy Policy"),
        )
    ]
    return {
        "site_pages": pages,
        "cms_menus": [_record(
            slug,
            "cms",
            "cms_menus",
            "primary",
            document_key="menu.sample-primary",
            key="sample-primary",
            title="Sample Primary Navigation",
            location="sample",
            schemaVersion="2.0.0",
            templateKey="starter-mega-menu",
            presentation={
                "desktopMode": "mega",
                "mobileMode": "accordion",
                "interaction": "hover",
                "alignment": "left",
                "maxWidth": "72rem",
                "promoPosition": "end",
            },
            columns=[
                {"width": "1fr", "sections": [{"heading": "Explore", "links": [{"title": "Home", "href": "/"}, {"title": "About", "href": "/about"}]}]},
                {"width": "1fr", "sections": [{"heading": "Work with us", "links": [{"title": "Services", "href": "/services"}, {"title": "Contact", "href": "/contact"}]}]},
            ],
            promo={"title": f"Discover {name}", "description": "A labelled sample promotion.", "href": "/about", "ctaLabel": "Learn more", "alt": f"{name} promotion"},
            isActive=False,
        )],
        "cms_header": [_record(
            slug,
            "cms",
            "cms_header",
            "default",
            name="Sample Header",
            document_key="header.sample",
            schemaVersion="2.0.0",
            templateKey="commerce-standard-header",
            menuKey="sample-primary",
            status=False,
            theme={"layout": "horizontal", "stickyHeader": True, "container": "boxed", "headerHeight": 72, "isActive": False},
            logo={"text": name, "alt": name, "link": "/", "isActive": False},
            WebsiteName={"title": name, "subTitle": "Welcome", "url": "/", "isActive": False},
            menu=[{"label": "Home", "path": "/", "isActive": True}, {"label": "About", "path": "/about", "isActive": True}],
            actions=[{"type": "search", "path": "/search", "isActive": True}],
            mobileMenu={"enabled": True, "position": "left", "showSearch": True, "showAuth": True},
        )],
        "cms_footer": [_record(
            slug,
            "cms",
            "cms_footer",
            "default",
            name="Sample Footer",
            document_key="footer.sample",
            tenant_slug=slug,
            schemaVersion="2.0.0",
            templateKey="commerce-standard-footer",
            type="section",
            component="footer",
            variant="standard",
            props={"theme": "dark", "paddingTop": 56, "paddingBottom": 24, "showBackToTop": True},
            blocks=[
                {"id": "brand", "type": "block", "component": "brand", "props": {"alignment": "left"}, "items": [{"id": "brand-name", "type": "text", "props": {"content": name, "tag": "strong"}}]},
                {"id": "company-links", "type": "block", "component": "link-group", "props": {"title": "Company", "menuKey": "sample-primary"}, "items": [{"id": "about", "type": "link", "props": {"label": "About", "href": "/about"}}, {"id": "contact", "type": "link", "props": {"label": "Contact", "href": "/contact"}}]},
                {"id": "bottom", "type": "block", "component": "bottom-bar", "props": {"copyright": f"© 2026 {name}"}, "items": [{"id": "privacy", "type": "link", "props": {"label": "Privacy", "href": "/privacy"}}]},
            ],
            isActive=False,
        )],
        "cms_blogs": [_record(slug, "cms", "cms_blogs", "welcome", title=f"Welcome to {name}", slug="welcome", excerpt="Sample draft article for Admin calibration.")],
        "cms_testimonials": [_record(slug, "cms", "cms_testimonials", "sample", name="Sample Client", quote=f"{name} delivered a thoughtful experience.")],
        "cms_projects": [_record(slug, "cms", "cms_projects", "sample", title="Sample Project", slug="sample-project", summary="Representative portfolio record.")],
        "forms": [_record(slug, "cms", "forms", "contact", name="Contact Form", key="contact", fields=[{"key": "name", "type": "text", "required": True}, {"key": "email", "type": "email", "required": True}, {"key": "message", "type": "textarea", "required": True}])],
        "form_responses": [_record(slug, "cms", "form_responses", "sample", formKey="contact", values={"name": "Sample Visitor", "email": "visitor@example.test", "message": "Sample enquiry."})],
    }


def _business_records(slug: str, name: str) -> dict[str, list[dict[str, Any]]]:
    return {
        "discovery_profiles": [_record(slug, "business", "discovery_profiles", "profile", document_key="discovery", businessName=name, summary=f"{name} sample business portfolio.", goals=["grow visibility", "manage enquiries"])],
        "business_services": [
            _record(slug, "business", "business_services", "strategy", name="Business Strategy", slug="business-strategy", description="Representative consulting service.", priceOnRequest=True),
            _record(slug, "business", "business_services", "delivery", name="Managed Delivery", slug="managed-delivery", description="Representative managed service.", priceOnRequest=True),
        ],
        "business_contacts": [_record(slug, "business", "business_contacts", "primary", name="Primary Office", email=f"hello@{slug}.example.test", phone="+91 90000 00000", city="Jaipur", country="IN")],
        "business_crm_contacts": [_record(slug, "business", "business_crm_contacts", "sample-lead", name="Sample Business Lead", email="lead@example.test", stage="qualified", source="website")],
    }


def _commerce_records(slug: str, name: str, customer_id: str) -> dict[str, list[dict[str, Any]]]:
    category_id = _object_id(f"{slug}:commerce:category")
    product_id = _object_id(f"{slug}:commerce:product")
    warehouse_id = _object_id(f"{slug}:commerce:warehouse")
    order_id = _object_id(f"{slug}:commerce:order")
    attribute_definitions = [
        _record(
            slug,
            "commerce",
            "commerce_attribute_definitions",
            key,
            key=key,
            label=label,
            dataType=data_type,
            filterable=filterable,
            source="sample-calibration",
        )
        for key, label, data_type, filterable in (
            ("material", "Material", "text", True),
            ("colour", "Colour", "text", True),
            ("size", "Size", "text", True),
            ("finish", "Finish", "text", True),
            ("care-instructions", "Care instructions", "long_text", False),
        )
    ]
    return {
        "commerce_categories": [_record(slug, "commerce", "commerce_categories", "featured", _id=category_id, name="Featured", slug="featured", description="Sample product category.", pageStatus="draft")],
        "commerce_attribute_definitions": attribute_definitions,
        "commerce_products": [_record(slug, "commerce", "commerce_products", "sample-product", _id=product_id, name=f"{name} Sample Product", slug="sample-product", description="Representative product for Admin calibration.", categoryIds=[str(category_id)], price=249900, currency="INR", inventory=12, sku="SAMPLE-001")],
        "commerce_warehouses": [_record(slug, "commerce", "commerce_warehouses", "primary", _id=warehouse_id, name="Primary Warehouse", code="WH-PRIMARY", city="Jaipur", country="IN")],
        "commerce_warehouse_stocks": [_record(slug, "commerce", "commerce_warehouse_stocks", "sample-stock", productId=str(product_id), warehouseId=str(warehouse_id), quantity=12, reserved=1)],
        "commerce_orders": [_record(slug, "commerce", "commerce_orders", "sample-order", _id=order_id, orderNumber="SAMPLE-1001", customerId=customer_id, customerEmail=f"{slug}.customer@example.test", currency="INR", subtotal=249900, total=249900, paymentStatus="sample_pending", fulfillmentStatus="unfulfilled", lines=[{"productId": str(product_id), "name": f"{name} Sample Product", "quantity": 1, "unitPrice": 249900}])],
        "commerce_coupons": [_record(slug, "commerce", "commerce_coupons", "welcome", code="SAMPLE10", discountType="percentage", value=10, active=False)],
        "commerce_payment_intents": [_record(slug, "commerce", "commerce_payment_intents", "sample", orderId=str(order_id), provider="sample", amount=249900, currency="INR", status="requires_configuration")],
        "commerce_shipping_rate_quotes": [_record(slug, "commerce", "commerce_shipping_rate_quotes", "standard", provider="sample", service="Standard", amount=0, currency="INR", status="sample")],
        "commerce_returns": [_record(
            slug,
            "commerce",
            "commerce_returns",
            "sample",
            order_id=str(order_id),
            return_number="SAMPLE-RET-1001",
            reason_summary="Sample return workflow",
            inventory_restocked=False,
            status="draft",
        )],
        "commerce_fulfillments": [_record(
            slug,
            "commerce",
            "commerce_fulfillments",
            "sample",
            order_id=str(order_id),
            warehouse_id=str(warehouse_id),
            fulfillment_number="SAMPLE-FUL-1001",
            created_by_user_id=customer_id,
            status="draft",
        )],
    }


def _hotel_records(slug: str, name: str, customer_id: str) -> dict[str, list[dict[str, Any]]]:
    property_id = _object_id(f"{slug}:hotel:property")
    room_type_id = _object_id(f"{slug}:hotel:room-type")
    room_id = _object_id(f"{slug}:hotel:room")
    reservation_id = _object_id(f"{slug}:hotel:reservation")
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    return {
        "hotel_room_types": [_record(slug, "hotel", "hotel_room_types", "deluxe", _id=room_type_id, name="Deluxe Room", code="DLX", capacity=2, baseRate=650000, currency="INR")],
        "hotel_rooms": [_record(slug, "hotel", "hotel_rooms", "101", _id=room_id, roomTypeId=str(room_type_id), roomNumber="101", floor=1, housekeepingStatus="sample")],
        "hotel_guest_profiles": [_record(slug, "hotel", "hotel_guest_profiles", "sample-guest", userId=customer_id, name="Sample Guest", email=f"{slug}.customer@example.test", phone="+91 90000 00001")],
        "hotel_reservations": [_record(slug, "hotel", "hotel_reservations", "sample-booking", _id=reservation_id, roomId=str(room_id), guestUserId=customer_id, confirmationCode="SAMPLE-BOOKING", checkIn=tomorrow, checkOut=tomorrow + timedelta(days=2), total=1300000, currency="INR", status="draft")],
        "hotel_stays": [_record(slug, "hotel", "hotel_stays", "sample-stay", reservationId=str(reservation_id), roomId=str(room_id), status="draft")],
        "hotel_housekeeping_tasks": [_record(slug, "hotel", "hotel_housekeeping_tasks", "sample-task", roomId=str(room_id), roomNumber="101", task="Arrival inspection", priority="medium", status="draft")],
        "hotel_maintenance_tickets": [_record(slug, "hotel", "hotel_maintenance_tickets", "sample-ticket", roomId=str(room_id), title="Sample preventive check", priority="low", status="draft")],
        "hotel_staff_members": [_record(slug, "hotel", "hotel_staff_members", "manager", name="Sample Hotel Manager", role="manager", email=f"manager@{slug}.example.test")],
        "hotel_folios": [_record(slug, "hotel", "hotel_folios", "sample-folio", reservationId=str(reservation_id), balance=1300000, currency="INR", status="draft")],
        "hotel_night_audits": [_record(slug, "hotel", "hotel_night_audits", "sample-audit", businessDate=datetime.now(UTC).date().isoformat(), roomsOccupied=0, revenue=0, status="draft")],
    }


def _travel_records(slug: str, name: str, customer_id: str) -> dict[str, list[dict[str, Any]]]:
    package_id = _object_id(f"{slug}:travel:package")
    departure_id = _object_id(f"{slug}:travel:departure")
    departure = datetime.now(UTC) + timedelta(days=30)
    return {
        "travel_packages": [_record(slug, "travel", "travel_packages", "jaipur", _id=package_id, code="SAMPLE-JAI-01", slug="jaipur-cultural-escape", title=f"{name} Jaipur Cultural Escape", summary="Representative four-day travel package.", origin_city="Delhi", destination_city="Jaipur", destination_country="IN", duration_days=4, base_price_minor=3499000, currency="INR", status="draft")],
        "travel_itinerary_days": [
            _record(slug, "travel", "travel_itinerary_days", f"day-{day}", package_id=str(package_id), day_number=day, title=title, summary=title)
            for day, title in ((1, "Arrival and heritage walk"), (2, "Amber Fort and local cuisine"), (3, "Craft and market experience"), (4, "Departure"))
        ],
        "travel_departures": [_record(slug, "travel", "travel_departures", "sample", _id=departure_id, package_id=str(package_id), departure_date=departure.date().isoformat(), return_date=(departure + timedelta(days=4)).date().isoformat(), seats_total=16, seats_available=14, status="draft")],
        "travel_leads": [_record(slug, "travel", "travel_leads", "sample", interested_package_id=str(package_id), departure_id=str(departure_id), customer_id=customer_id, contact_name="Sample Traveller", contact_phone="+91 90000 00002", travelers_count=2, status="draft")],
        "travel_activities": [_record(slug, "travel", "travel_activities", "heritage-walk", name="Heritage Walk", city="Jaipur", durationMinutes=180, status="draft")],
        "travel_transfers": [_record(slug, "travel", "travel_transfers", "airport", name="Airport Transfer", vehicleType="sedan", capacity=3, status="draft")],
    }


def _prompt_records(
    slug: str,
    name: str,
    pack: str,
) -> list[dict[str, Any]]:
    domain_labels = ", ".join(item["label"] for item in DOMAIN_REGISTRY[pack])
    shared_inputs = """
BUSINESS_NAME={{BUSINESS_NAME}}
BUSINESS_SUMMARY={{BUSINESS_SUMMARY}}
INDUSTRY={{INDUSTRY}}
PRIMARY_AUDIENCE={{PRIMARY_AUDIENCE}}
PRIMARY_LOCATION={{PRIMARY_LOCATION}}
PRIMARY_LANGUAGE={{PRIMARY_LANGUAGE}}
PRIMARY_GOAL={{PRIMARY_GOAL}}
BRAND_TONE={{BRAND_TONE}}
PRIMARY_KEYWORDS={{PRIMARY_KEYWORDS}}
COMPETITORS_OR_REFERENCES={{COMPETITORS_OR_REFERENCES}}
KNOWN_FACTS_AND_CONSTRAINTS={{KNOWN_FACTS_AND_CONSTRAINTS}}
""".strip()
    data_prompt = f"""
You are preparing a governed Kalp {pack.title()} data proposal for {name}
({slug}). Work in exactly one language: {{{{PRIMARY_LANGUAGE}}}}. Do not mix
languages. Do not invent legal, financial, inventory, availability, customer,
order, booking, price, review or performance facts. If an input is missing,
return it in missingInputs and do not silently fabricate it.

User inputs:
{shared_inputs}

Create a complete, SEO-aware draft for these domains: {domain_labels}.
Fill every applicable descriptive, operational, contact, localization,
taxonomy, status, SEO title, SEO description, canonical slug, internal-link,
image-alt and structured-data field. Keep sample transactional records clearly
marked sampleData=true and never claim that they are live transactions.

Return strict JSON with:
1. language
2. missingInputs[]
3. assumptions[]
4. collectionProposals[] containing collection, operation="draft_upsert",
   stableKey, values and validationNotes
5. adminReview[] containing domain, proposedEditor, unavailableEditor and reason
6. seoPlan containing primaryKeyword, secondaryKeywords, searchIntent,
   titleTemplate, metaDescriptionTemplate, canonicalPath, internalLinks,
   structuredDataTypes and accessibilityNotes
7. validationChecklist[]

This is a proposal only. Do not publish, execute database writes, create real
orders/customers/bookings, or weaken permissions.
""".strip()
    seo_prompt = f"""
Audit and improve the SEO of the Kalp {pack.title()} records for {name}
({slug}) in exactly one language: {{{{PRIMARY_LANGUAGE}}}}.

User inputs:
{shared_inputs}

Use only supplied facts and persisted business evidence. Review content
completeness, keyword intent, titles, descriptions, slugs, canonical paths,
headings, image alt text, internal links, local relevance, schema.org types,
duplicate content, accessibility and conversion clarity. Never invent rankings,
traffic, reviews, prices, availability or business claims.

Return strict JSON with:
1. language
2. missingInputs[]
3. pageFindings[] with path, severity, evidence, recommendation and editorPath
4. proposedChanges[] with targetCollection, stableKey, field, before, after,
   rationale and approvalRequired=true
5. keywordMap[]
6. internalLinkMap[]
7. structuredDataPlan[]
8. validationChecklist[]

Do not persist or publish. All changes remain drafts until approved through
Business Core.
""".strip()
    return [
        _record(
            slug,
            pack,
            "prompts",
            "data-creation",
            promptId=f"{pack}-data-creation-v1",
            name=f"{pack.title()} complete data creation",
            purpose=f"Create a complete, one-language {pack} data proposal",
            targetPrompt=data_prompt,
            editable=True,
        ),
        _record(
            slug,
            pack,
            "prompts",
            "seo",
            promptId=f"{pack}-seo-v1",
            name=f"{pack.title()} SEO improvement",
            purpose=f"Audit and propose one-language SEO improvements for {pack}",
            targetPrompt=seo_prompt,
            editable=True,
        ),
    ]


def compatible_packs(vertical: str | None, *, db: Session | None = None) -> list[str]:
    normalized = str(vertical or "cms").strip().lower()
    if db is not None:
        from app.services.vertical_definitions import get_approved_vertical_projection

        projection = get_approved_vertical_projection(
            db,
            vertical_key_or_alias=normalized,
        )
        if projection is not None:
            return [
                pack
                for pack in projection["sampleDataPacks"]
                if pack in DOMAIN_REGISTRY
            ]
    packs = ["cms", "business"]
    if normalized in {"commerce", "ecommerce"}:
        packs.append("commerce")
    elif normalized == "hotel":
        packs.append("hotel")
    elif normalized == "travel":
        packs.append("travel")
    return packs


def _ensure_sample_customer(db: Session, *, tenant_id: str, slug: str) -> UserModel:
    email = f"{slug}.customer@example.test"
    user = db.scalar(select(UserModel).where(UserModel.email == email))
    if user is None:
        user = UserModel(
            id=str(uuid5(NAMESPACE_URL, f"{slug}:sample-customer")),
            email=email,
            hashed_password="!sample-account-disabled!",
            tenant_id=tenant_id,
            role="customer",
            name="Sample Customer",
            first_name="Sample",
            last_name="Customer",
            addresses=[
                {
                    "label": "Sample Address",
                    "line1": "1 Calibration Street",
                    "city": "Jaipur",
                    "state": "Rajasthan",
                    "postalCode": "302001",
                    "country": "IN",
                    "isDefault": True,
                }
            ],
            wishlist=[],
        )
        db.add(user)
        db.flush()
    return user


def calibrate_vertical_sample_data(
    db: Session,
    settings: Settings,
    *,
    tenant_slug: str,
    actor_user_id: str,
    requested_packs: list[str] | None = None,
) -> dict[str, Any]:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_slug}' was not found.")

    allowed = compatible_packs(tenant.vertical_packs, db=db)
    packs = requested_packs or allowed
    unknown = sorted(set(packs) - set(DOMAIN_REGISTRY))
    incompatible = sorted(set(packs) - set(allowed))
    if unknown:
        raise ValidationError(f"Unknown sample data packs: {', '.join(unknown)}.")
    if incompatible:
        raise ValidationError(
            "Requested packs are not compatible with the registered vertical: "
            + ", ".join(incompatible)
        )

    runtime = get_runtime_mongo_database(
        settings,
        database_name=tenant.mongo_db_name,
    )
    customer = _ensure_sample_customer(
        db,
        tenant_id=str(tenant.id),
        slug=tenant.slug,
    )
    builders = {
        "cms": lambda: _cms_records(tenant.slug, tenant.display_name),
        "business": lambda: _business_records(tenant.slug, tenant.display_name),
        "commerce": lambda: _commerce_records(tenant.slug, tenant.display_name, str(customer.id)),
        "hotel": lambda: _hotel_records(tenant.slug, tenant.display_name, str(customer.id)),
        "travel": lambda: _travel_records(tenant.slug, tenant.display_name, str(customer.id)),
    }

    collection_counts: dict[str, int] = {}
    for pack in packs:
        pack_records = builders[pack]()
        pack_records["prompts"] = _prompt_records(
            tenant.slug,
            tenant.display_name,
            pack,
        )
        for collection_name, records in pack_records.items():
            collection = runtime[collection_name]
            for record in records:
                sample_key = str(record["sampleKey"])
                collection.replace_one(
                    {"sampleKey": sample_key},
                    record,
                    upsert=True,
                )
            collection_counts[collection_name] = (
                collection_counts.get(collection_name, 0) + len(records)
            )

    manifest = {
        "sampleKey": f"{SAMPLE_DATASET_VERSION}:{tenant.slug}:manifest",
        "sampleData": True,
        "sampleDatasetVersion": SAMPLE_DATASET_VERSION,
        "tenantId": str(tenant.id),
        "tenantSlug": tenant.slug,
        "vertical": tenant.vertical_packs,
        "packs": packs,
        "collections": collection_counts,
        "updatedAt": datetime.now(UTC),
        "updatedBy": actor_user_id,
    }
    runtime["sample_dataset_manifests"].replace_one(
        {"sampleKey": manifest["sampleKey"]},
        manifest,
        upsert=True,
    )
    if "cms" in packs:
        # Direct fixture upserts bypass CMS repositories, so clear every shell
        # composition cache before Admin requests the calibrated records.
        from app.services.cms.cache import invalidate_cms_runtime_cache

        invalidate_cms_runtime_cache(tenant.mongo_db_name)
    platform_repository.create_audit_event(
        db,
        tenant_id=str(tenant.id),
        actor_user_id=actor_user_id,
        action="platform.business.sample_data.calibrated",
        subject_type="tenant",
        subject_id=str(tenant.id),
        metadata_json={
            "sampleDatasetVersion": SAMPLE_DATASET_VERSION,
            "packs": packs,
            "collections": collection_counts,
        },
    )
    db.commit()
    return {
        "sampleDatasetVersion": SAMPLE_DATASET_VERSION,
        "tenant": {
            "id": str(tenant.id),
            "slug": tenant.slug,
            "database": tenant.mongo_db_name,
            "vertical": tenant.vertical_packs,
        },
        "packs": packs,
        "collections": collection_counts,
        "sampleCustomer": {
            "id": str(customer.id),
            "email": customer.email,
            "loginEnabled": False,
        },
        "sampleData": True,
        "idempotent": True,
    }


def domain_inventory(
    db: Session,
    settings: Settings,
    *,
    tenant_slug: str,
) -> list[dict[str, Any]]:
    tenant = platform_repository.get_tenant_by_slug(db, tenant_slug)
    if tenant is None:
        raise NotFoundError(f"Tenant '{tenant_slug}' was not found.")
    runtime = get_runtime_mongo_database(settings, database_name=tenant.mongo_db_name)
    packs = compatible_packs(tenant.vertical_packs, db=db)
    rows: list[dict[str, Any]] = []
    for pack in packs:
        for domain in DOMAIN_REGISTRY[pack]:
            authority = domain.get("authority", "mongodb")
            if authority == "postgresql":
                count = int(
                    db.scalar(
                        select(func.count())
                        .select_from(UserModel)
                        .where(UserModel.tenant_id == str(tenant.id))
                    )
                    or 0
                )
            else:
                count = int(runtime[domain["collection"]].count_documents({}))
            rows.append(
                {
                    **domain,
                    "pack": pack,
                    "authority": authority,
                    "count": count,
                    "available": count > 0,
                }
            )
    prompt_count = int(runtime["prompts"].count_documents({}))
    rows.append(
        {
            "key": "prompts",
            "label": "Vertical data & SEO prompts",
            "collection": "prompts",
            "adminPath": "/prompts",
            "pack": "shared",
            "authority": "mongodb",
            "count": prompt_count,
            "available": prompt_count > 0,
        }
    )
    return rows
