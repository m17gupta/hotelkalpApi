from collections import OrderedDict, defaultdict
from datetime import UTC, datetime
from functools import lru_cache
import re
import time
from typing import Protocol

from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError
from motor.motor_asyncio import AsyncIOMotorClient
from motor.core import AgnosticDatabase, AgnosticCollection
from fastapi import Depends

from app.core.config import Settings, get_settings

# Patch MotorClient to avoid issues with some libraries incorrectly checking for attributes.
if not hasattr(AsyncIOMotorClient, "append_metadata"):
    AsyncIOMotorClient.append_metadata = lambda self, metadata: None

RUNTIME_COLLECTIONS = {
    "business_blueprints": "business_blueprints_v2",
    "business_blueprints_v2": "business_blueprints_v2",
    "cms_menus": "cms_menus",
    "cms_header": "cms_header",
    "cms_footer": "cms_footer",
    "cms_composition_revisions": "cms_composition_revisions",
    "cms_composition_assignments": "cms_composition_assignments",
    "cms_page_revisions": "cms_page_revisions",
    "cms_page_revision_operations": "cms_page_revision_operations",
    "cms_audit_events": "cms_audit_events",
    "cms_blogs": "cms_blogs",
    "cms_testimonials": "cms_testimonials",
    "cms_projects": "cms_projects",
    "forms": "forms",
    "form_responses": "form_responses",
    "customers": "customers",

    # "site_pages": "site_pages",
    # "discovery_profiles": "discovery_profiles",
    # "builder_pages": "builder_pages",
    # "form_responses": "form_responses",
    # "ai_knowledge": "ai_knowledge_documents",
    # "import_staging": "import_staging_documents",
    # "discovery_ snapshots": "discovery_snapshots",
}

VERTICAL_COLLECTIONS: dict[str, list[str]] = {
    "commerce": [
        "commerce_categories",
        "commerce_manufacturers",
        "commerce_vendors",
        "commerce_collections",
        "commerce_attributes",
        "commerce_attribute_sets",
        "commerce_products",
        "commerce_variants",
        "commerce_warehouses",
        "commerce_warehouse_stocks",
        "commerce_stock_ledger_entries",
        "commerce_product_attribute_values",
        "commerce_variant_attribute_values",
        "commerce_tax_profiles",
        "commerce_price_lists",
        "commerce_price_list_items",
        "commerce_coupons",
        "commerce_coupon_redemptions",
        "commerce_coupon_usage",
        "commerce_carts",
        "commerce_checkout_quotes",
        "commerce_checkout_idempotency",
        "commerce_payment_intents",
        "commerce_inventory_reservations",
        "commerce_webhook_events",
        "commerce_shipping_rate_quotes",
        "commerce_orders",
        "commerce_order_lines",
        "commerce_fulfillments",
        "commerce_fulfillment_lines",
        "commerce_shipments",
        "commerce_payments",
        "commerce_refunds",
        "commerce_invoices",
        "commerce_returns",
        "commerce_return_lines",
        "storefront_order_lookup_challenges",
        "storefront_support_requests",
        "storefront_support_idempotency",
        "storefront_exchange_policies",
        "storefront_exchange_idempotency",
        "storefront_customer_session_challenges",
        "storefront_customer_sessions",
        "storefront_customer_addresses",
        "storefront_customer_address_idempotency",
        "storefront_customer_saved_items",
        "storefront_customer_saved_item_idempotency",
        "commerce_reviews",
        "storefront_customer_review_idempotency",
        "commerce_settlements",
        "commerce_settlement_entries",
    ],
    "hotel": [
        "hotel_properties",
        "hotel_room_types",
        "hotel_rooms",
        "hotel_meal_plans",
        "hotel_guest_profiles",
        "hotel_rate_plans",
        "hotel_availability_rules",
        "hotel_reservations",
        "hotel_stays",
        "hotel_room_moves",
        "hotel_guest_documents",
        "hotel_folios",
        "hotel_folio_charges",
        "hotel_payments",
        "hotel_refunds",
        "hotel_staff_members",
        "hotel_shifts",
        "hotel_night_audits",
        "hotel_housekeeping_tasks",
        "hotel_maintenance_tickets",
        "hotel_property_profiles",
        "hotel_amenity_catalogs",
        "hotel_nearby_places",
        "kalp_hotel_settings",
        "kalp_hotel_room_types",
        "kalp_hotel_rooms",
        "kalp_hotel_amenities",
        "kalp_hotel_amenity_categories",
        "kalp_hotel_bookings",
        "kalp_hotel_customers",
        "kalp_hotel_gallery",
        "kalp_hotel_meal_plans",
        "kalp_hotel_nearby_places",
        "kalp_hotel_pages",
        "kalp_hotel_pricing",
        "kalp_hotel_pricing_rules",
        "kalp_hotel_availability",
        "kalp_hotel_staff",
        "kalp_hotel_testimonials",
        "kalp_hotel_housekeeping",
        "kalp_hotel_maintenance",
        "kalp_hotel_lost_found",
    ],
    "travel": [
        "hotels",
        "activities",
        "transfers",
        "travel_packages",
        "travel_itinerary_days",
        "travel_departures",
        "travel_leads",
        "travel_tickets",
        "travel_settings",
    ],
    "real_estate": [
        "rea_users",
        "real_estate_companies",
        "real_estate_properties",
        "real_estate_property_media",
        "real_estate_property_amenities",
        "real_estate_customers",
        "real_estate_saved_properties",
        "real_estate_enquiries",
        "real_estate_site_visits",
        "real_estate_property_inquiries",
        "real_estate_property_visits",
        "real_estate_leads",
        "real_estate_transactions",
        "real_estate_conversations",
        "real_estate_messages",
        "real_estate_notifications",
        "real_estate_subscriptions",
        "real_estate_settings",
        "real_estate_case_studies",
        "real_estate_microsites",
    ],
    "rental": [
        "rental_vehicles",
        "rental_rate_plans",
        "rental_bookings",
        "rental_inspections",
        "rental_charges",
        "rental_settings",
        "rental_locations",
        "rental_maintenance",
    ],
    "clinic": [
        "clinic_settings",
        "clinic_departments",
        "clinic_doctors",
        "clinic_beds",
        "clinic_patients",
        "clinic_appointments",
        "clinic_clinical_notes",
        "clinic_lab_tests",
        "clinic_lab_orders",
        "clinic_medicines",
        "clinic_prescriptions",
    ],
    "bizcred": [
        "bizcred_businesses",
    ],
    "healthcare": [
        "healthcare_tenants",
        "healthcare_tenant_settings",
        "healthcare_tenant_branches",
        "healthcare_users",
        "healthcare_roles",
        "healthcare_permissions",
        "healthcare_user_sessions",
        "healthcare_staff",
        "healthcare_departments",
        "healthcare_doctor_profiles",
        "healthcare_nurse_profiles",
        "healthcare_staff_schedules",
        "healthcare_patients",
        "healthcare_patient_addresses",
        "healthcare_patient_emergency_contacts",
        "healthcare_patient_medical_history",
        "healthcare_patient_documents",
        "healthcare_patient_insurance",
        "healthcare_appointments",
        "healthcare_appointment_slots",
        "healthcare_appointment_status_logs",
        "healthcare_consultations",
        "healthcare_medical_records",
        "healthcare_diagnoses",
        "healthcare_prescriptions",
        "healthcare_prescription_items",
        "healthcare_vitals",
        "healthcare_clinical_notes",
        "healthcare_lab_tests",
        "healthcare_lab_orders",
        "healthcare_lab_reports",
        "healthcare_diagnostic_centers",
        "healthcare_medicines",
        "healthcare_medicine_categories",
        "healthcare_inventory",
        "healthcare_stock_movements",
        "healthcare_pharmacy_orders",
        "healthcare_invoices",
        "healthcare_invoice_items",
        "healthcare_payments",
        "healthcare_payment_transactions",
        "healthcare_refunds",
        "healthcare_insurance_claims",
        "healthcare_expenses",
        "healthcare_video_sessions",
        "healthcare_video_call_logs",
        "healthcare_meeting_tokens",
        "healthcare_consultation_recordings",
        "healthcare_rooms",
        "healthcare_beds",
        "healthcare_admissions",
        "healthcare_discharges",
        "healthcare_ward_management",
        "healthcare_ambulances",
        "healthcare_notifications",
        "healthcare_notification_templates",
        "healthcare_email_logs",
        "healthcare_sms_logs",
        "healthcare_push_notifications",
        "healthcare_support_tickets",
        "healthcare_blogs",
        "healthcare_faqs",
        "healthcare_testimonials",
        "healthcare_pages",
        "healthcare_banners",
        "healthcare_plans",
        "healthcare_subscriptions",
        "healthcare_feature_flags",
        "healthcare_tenant_usage",
        "healthcare_billing_history",
        "healthcare_api_keys",
        "healthcare_webhooks",
        "healthcare_analytics_events",
        "healthcare_activity_logs",
        "healthcare_system_logs",
        "healthcare_audit_logs",
        "healthcare_reports",
        "healthcare_specializations",
        "healthcare_diseases",
        "healthcare_symptoms_master",
        "healthcare_medicine_master",
        "healthcare_lab_test_master",
        "healthcare_countries",
        "healthcare_states",
        "healthcare_cities"
    ]
}


@lru_cache
def get_mongo_client(mongo_url: str) -> MongoClient:
    return MongoClient(
        mongo_url,
        tz_aware=True,
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
        socketTimeoutMS=10000,
        maxPoolSize=50,
        maxIdleTimeMS=60000,
    )


@lru_cache
def get_motor_client(mongo_url: str) -> AsyncIOMotorClient:
    return AsyncIOMotorClient(
        mongo_url,
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
        socketTimeoutMS=10000,
        maxPoolSize=50,
        maxIdleTimeMS=60000,
    )


def _normalize_mongo_name_segment(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    return normalized or "tenant"


def build_runtime_database_name(settings: Settings, *, tenant_slug: str) -> str:
    tenant_name = _normalize_mongo_name_segment(tenant_slug)
    if tenant_name.startswith("kp_"):
        return tenant_name
    return f"kp_{tenant_name}"


_MONGO_URL_CACHE_MAX = 512
_MONGO_URL_CACHE_TTL_SECONDS = 300.0
_mongo_url_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()


def clear_mongo_url_cache(database_name: str) -> None:
    _mongo_url_cache.pop(database_name, None)


def _get_mongo_url_for_db(settings: Settings, database_name: str | None) -> str:
    if not database_name or not database_name.startswith("kp_"):
        return settings.runtime_mongo_url

    now = time.monotonic()
    cached = _mongo_url_cache.get(database_name)
    if cached is not None:
        expires_at, cached_url = cached
        if now < expires_at:
            _mongo_url_cache.move_to_end(database_name)
            return cached_url
        _mongo_url_cache.pop(database_name, None)

    mongo_url = settings.runtime_mongo_url
    try:
        from app.db.session import get_session_factory
        from app.db.models import TenantModel
        from sqlalchemy import select

        session_factory = get_session_factory(settings.database_url)
        with session_factory() as db:
            tenant_uri = db.scalar(
                select(TenantModel.mongo_uri).where(TenantModel.mongo_db_name == database_name)
            )
            if tenant_uri:
                mongo_url = tenant_uri
    except Exception:
        # Never cache the fallback URL on transient SQL failures.
        return mongo_url

    _mongo_url_cache[database_name] = (now + _MONGO_URL_CACHE_TTL_SECONDS, mongo_url)
    _mongo_url_cache.move_to_end(database_name)
    while len(_mongo_url_cache) > _MONGO_URL_CACHE_MAX:
        _mongo_url_cache.popitem(last=False)
    return mongo_url


def get_runtime_mongo_database(settings: Settings, *, database_name: str | None = None) -> Database:
    resolved_db_name = database_name or settings.runtime_mongo_db
    url = _get_mongo_url_for_db(settings, resolved_db_name)
    return get_mongo_client(url)[resolved_db_name]


def get_runtime_motor_database(settings: Settings, *, database_name: str | None = None) -> AgnosticDatabase:
    resolved_db_name = database_name or settings.runtime_mongo_db
    url = _get_mongo_url_for_db(settings, resolved_db_name)
    return get_motor_client(url)[resolved_db_name]

def get_runtime_motor_client_only(settings: Settings) -> AsyncIOMotorClient:
    return get_motor_client(settings.runtime_mongo_url)


def get_tenant_collection(settings: Settings, database_name: str, collection_name: str):
    db = get_runtime_mongo_database(settings, database_name=database_name)
    return db[collection_name]


def get_tenant_motor_collection(settings: Settings, database_name: str, collection_name: str) -> AgnosticCollection:
    db = get_runtime_motor_database(settings, database_name=database_name)
    return db[collection_name]


class RuntimeDocumentStore(Protocol):
    def get_immutable_document(self, *, collection: str, tenant_slug: str, document_key: str, database_name: str | None = None) -> dict[str, object] | None: ...

    def create_document_once(self, *, collection: str, tenant_slug: str, document_key: str, payload: dict[str, object], database_name: str | None = None) -> dict[str, object]: ...

    def get_document(self, *, collection: str, tenant_slug: str, document_key: str, database_name: str | None = None) -> dict[str, object] | None: ...

    def upsert_document(
        self,
        *,
        collection: str,
        tenant_slug: str,
        document_key: str,
        payload: dict[str, object],
        database_name: str | None = None,
    ) -> dict[str, object]: ...

    def list_documents(self, *, collection: str, tenant_slug: str, database_name: str | None = None) -> list[dict[str, object]]: ...

    def delete_document(self, *, collection: str, tenant_slug: str, document_key: str, database_name: str | None = None) -> bool: ...


class MemoryRuntimeDocumentStore:
    def __init__(self) -> None:
        self._collections: dict[str, dict[str, dict[str, object]]] = defaultdict(dict)

    def _composite_key(self, tenant_slug: str, document_key: str) -> str:
        return f"{tenant_slug}:{document_key}"

    def get_immutable_document(self, *, collection: str, tenant_slug: str, document_key: str, database_name: str | None = None) -> dict[str, object] | None:
        return self.get_document(collection=collection, tenant_slug=tenant_slug, document_key=document_key, database_name=database_name)

    def create_document_once(self, *, collection: str, tenant_slug: str, document_key: str, payload: dict[str, object], database_name: str | None = None) -> dict[str, object]:
        key = self._composite_key(tenant_slug, document_key)
        record = {"_id": key, "tenant_slug": tenant_slug, "document_key": document_key, "payload": payload, "updatedAt": datetime.now(tz=UTC).isoformat()}
        return self._collections[collection].setdefault(key, record)

    def get_document(self, *, collection: str, tenant_slug: str, document_key: str, database_name: str | None = None) -> dict[str, object] | None:
        return self._collections[collection].get(self._composite_key(tenant_slug, document_key))

    def upsert_document(
        self,
        *,
        collection: str,
        tenant_slug: str,
        document_key: str,
        payload: dict[str, object],
        database_name: str | None = None,
    ) -> dict[str, object]:
        record = {
            "_id": self._composite_key(tenant_slug, document_key),
            "tenant_slug": tenant_slug,
            "document_key": document_key,
            "payload": payload,
            "updatedAt": datetime.now(tz=UTC).isoformat(),
        }
        self._collections[collection][self._composite_key(tenant_slug, document_key)] = record
        return record

    def list_documents(self, *, collection: str, tenant_slug: str, database_name: str | None = None) -> list[dict[str, object]]:
        prefix = f"{tenant_slug}:"
        return [
            record
            for key, record in self._collections[collection].items()
            if key.startswith(prefix)
        ]

    def delete_document(self, *, collection: str, tenant_slug: str, document_key: str, database_name: str | None = None) -> bool:
        composite = self._composite_key(tenant_slug, document_key)
        if composite in self._collections[collection]:
            del self._collections[collection][composite]
            return True
        return False

    def clear(self) -> None:
        self._collections.clear()


class MongoRuntimeDocumentStore:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _collection_name(self, collection: str) -> str:
        if collection in RUNTIME_COLLECTIONS:
            return RUNTIME_COLLECTIONS[collection]
        # Allow passing the direct collection name for vertical-specific collections
        return collection

    def _database(self, database_name: str | None = None) -> Database:
        return get_runtime_mongo_database(self.settings, database_name=database_name)

    def get_immutable_document(self, *, collection: str, tenant_slug: str, document_key: str, database_name: str | None = None) -> dict[str, object] | None:
        return self._database(database_name=database_name)[self._collection_name(collection)].find_one({"_id": f"{tenant_slug}:{document_key}", "tenant_slug": tenant_slug})

    def create_document_once(self, *, collection: str, tenant_slug: str, document_key: str, payload: dict[str, object], database_name: str | None = None) -> dict[str, object]:
        from pymongo.errors import DuplicateKeyError
        target = self._database(database_name=database_name)[self._collection_name(collection)]
        key = f"{tenant_slug}:{document_key}"
        try:
            target.update_one({"_id": key}, {"$setOnInsert": {"tenant_slug": tenant_slug, "document_key": document_key, "payload": payload, "updatedAt": datetime.now(tz=UTC).isoformat()}}, upsert=True)
        except DuplicateKeyError:
            # Another worker inserted this exact immutable revision first.
            pass
        record = target.find_one({"_id": key, "tenant_slug": tenant_slug})
        if record is None:
            raise RuntimeError("Immutable runtime document was not persisted.")
        return record

    def get_document(self, *, collection: str, tenant_slug: str, document_key: str, database_name: str | None = None) -> dict[str, object] | None:
        document = self._database(database_name=database_name)[self._collection_name(collection)].find_one(
            {"tenant_slug": tenant_slug, "document_key": document_key}
        )
        return document

    def upsert_document(
        self,
        *,
        collection: str,
        tenant_slug: str,
        document_key: str,
        payload: dict[str, object],
        database_name: str | None = None,
    ) -> dict[str, object]:
        updatedAt = datetime.now(tz=UTC).isoformat()
        self._database(database_name=database_name)[self._collection_name(collection)].update_one(
            {"tenant_slug": tenant_slug, "document_key": document_key},
            {
                "$set": {
                    "tenant_slug": tenant_slug,
                    "document_key": document_key,
                    "payload": payload,
                    "updatedAt": updatedAt,
                }
            },
            upsert=True,
        )
        document = self.get_document(collection=collection, tenant_slug=tenant_slug, document_key=document_key, database_name=database_name)
        if document is None:
            raise RuntimeError("Mongo runtime document upsert did not return a document.")
        return document

    def list_documents(self, *, collection: str, tenant_slug: str, database_name: str | None = None) -> list[dict[str, object]]:
        cursor = self._database(database_name=database_name)[self._collection_name(collection)].find({"tenant_slug": tenant_slug})
        return list(cursor)

    def delete_document(self, *, collection: str, tenant_slug: str, document_key: str, database_name: str | None = None) -> bool:
        result = self._database(database_name=database_name)[self._collection_name(collection)].delete_one(
            {"tenant_slug": tenant_slug, "document_key": document_key}
        )
        return result.deleted_count > 0


@lru_cache
def get_memory_document_store() -> MemoryRuntimeDocumentStore:
    return MemoryRuntimeDocumentStore()


def get_runtime_document_store(
    settings: Settings = Depends(get_settings),
) -> RuntimeDocumentStore:
    if settings.runtime_doc_store_mode == "memory":
        return get_memory_document_store()
    return MongoRuntimeDocumentStore(settings)


def provision_runtime_document_store_for_tenant(
    settings: Settings,
    *,
    tenant_slug: str,
    vertical_pack: str | None = None,
) -> dict[str, object]:
    required_collections = list(RUNTIME_COLLECTIONS.values())
    module_collections: list[str] = []
    if vertical_pack and vertical_pack in VERTICAL_COLLECTIONS:
        module_collections.extend(VERTICAL_COLLECTIONS[vertical_pack])
    target_collections = required_collections + module_collections

    database_name = build_runtime_database_name(settings, tenant_slug=tenant_slug)
    if settings.runtime_doc_store_mode == "memory":
        return {
            "kind": "memory",
            "database": database_name,
            "collections": target_collections,
            "collections_created": required_collections,
            "collections_lazy": module_collections,
            "index_strategy": "in_memory",
        }

    database = get_runtime_mongo_database(settings, database_name=database_name)
    existing_collections = set(database.list_collection_names())
    created_collections: list[str] = []

    # MongoDB collections are schema-on-write. Create only the small shared
    # business-document contract here; feature/vertical collections are
    # created by their owning service when first used. Eagerly materialising a
    # complete Commerce, Hotel, Travel, or Healthcare pack left dozens of empty
    # collections in every tenant database and made the Admin database view
    # look materially more complex than the business actually was.
    for collection_name in required_collections:
        if collection_name not in existing_collections:
            database.create_collection(collection_name)
            created_collections.append(collection_name)

        database[collection_name].create_index(
            [("tenant_slug", 1), ("document_key", 1)],
            unique=True,
            sparse=True,
            name="tenant_slug_document_key_uq",
        )

    # Travel onboarding explicitly materialises its own authoring structures.
    # No sample packages, customers, reservations or supplier records are seeded.
    if vertical_pack == "travel":
        for name in module_collections:
            if name not in existing_collections:
                database.create_collection(name)
                created_collections.append(name)
        for key in ("code", "slug"):
            database["travel_packages"].create_index([(key, 1)], unique=True, sparse=True, name=f"travel_{key}_v1")
        database["travel_itinerary_days"].create_index([("package_id", 1), ("day_number", 1)], name="travel_itinerary_lookup_v1")
        for name in ("hotels", "activities", "transfers"):
            database[name].create_index([("enabled", 1), ("name", 1)], name="travel_listing_lookup_v1")
    return {
        "kind": "mongo",
        "database": database.name,
        "collections": target_collections,
        "collections_created": created_collections,
        "collections_lazy": [] if vertical_pack == "travel" else module_collections,
        "index_strategy": "travel_authoring_v1" if vertical_pack == "travel" else "tenant_slug_document_key_unique",
    }


def create_mongo_database(settings: Settings, *, database_name: str) -> dict[str, object]:
    if settings.runtime_doc_store_mode != "mongo":
        return {"kind": "memory", "database": database_name, "created": False}

    client = get_mongo_client(settings.runtime_mongo_url)
    existing = client.list_database_names()
    created = database_name not in existing

    database = client[database_name]
    if created:
        database.create_collection("_init", capped=True, size=4096)

    return {
        "kind": "mongo",
        "database": database_name,
        "created": created,
        "collections": sorted(database.list_collection_names()),
    }


def describe_tenant_runtime_document_store(settings: Settings, *, tenant_slug: str) -> dict[str, object]:
    database_name = build_runtime_database_name(settings, tenant_slug=tenant_slug)
    collections = list_mongo_collections(settings, database_name=database_name)
    return {
        "kind": "mongo" if settings.runtime_doc_store_mode == "mongo" else "memory",
        "mode": settings.runtime_doc_store_mode,
        "database": database_name,
        "collection_count": len(collections),
        "collections": collections,
    }


def list_mongo_collections(settings: Settings, *, database_name: str) -> list[str]:
    if settings.runtime_doc_store_mode == "mongo":
        try:
            database = get_runtime_mongo_database(settings, database_name=database_name)
            return sorted(database.list_collection_names())
        except PyMongoError:
            return []
    return []


def describe_runtime_document_store(settings: Settings) -> dict[str, object]:
    return {
        "kind": "mongo",
        "mode": settings.runtime_doc_store_mode,
        "database": settings.runtime_mongo_db,
        "tenant_database_strategy": "per_tenant_database",
        "tenant_database_pattern": "kp_{tenant_slug}",
        "required_collections": RUNTIME_COLLECTIONS,
        "lazy_vertical_collections": VERTICAL_COLLECTIONS,
        "provisioning_policy": "required_eager_vertical_lazy",
    }


def _drop_test_mongo_databases(settings: Settings) -> None:
    if settings.env not in {"test", "testing"}:
        return
    if settings.runtime_doc_store_mode != "mongo":
        return

    target_names = {
        settings.runtime_mongo_db,
        settings.ai_mongo_db,
    }

    client = get_mongo_client(settings.runtime_mongo_url)

    try:
        # Never sweep every ``kp_`` database. A test process can inherit a
        # remote URI from its environment, and ``kp_`` is also the production
        # tenant namespace. Cleanup is restricted to the two explicitly
        # configured test databases.
        for database_name in target_names:
            if database_name.endswith("_test") and database_name in client.list_database_names():
                client.drop_database(database_name)
    except PyMongoError:
        # Keep cache clearing resilient when Mongo is unavailable; tests that
        # require Mongo will still fail at their actual call sites.
        return


def clear_mongo_cache() -> None:
    settings = get_settings()
    _drop_test_mongo_databases(settings)
    get_mongo_client.cache_clear()
    get_motor_client.cache_clear()
    get_memory_document_store.cache_clear()
