from __future__ import annotations
from datetime import UTC, datetime
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.db.models import BusinessAllocationModel, CommercialAccountModel, TenantModel
from app.repositories.platform import create_audit_event

CATALOG_VERSION = "business-allocation/v2"
VERTICAL_ALIASES = {
    'ecommerce': 'commerce', 'e-commerce': 'commerce', 'hospitality': 'hotel',
    # CMS is a shared module. Legacy CMS/general tenants project to Portfolio.
    'cms': 'portfolio', 'website': 'portfolio', 'general': 'portfolio',
}
VERTICALS = {
    "portfolio": {
        "label": "Portfolio",
        "status": "ready",
        "modules": {},
    },
    "commerce": {
        "label": "Commerce",
        "status": "ready",
        "modules": {
            "commerce.catalog": ["commerce.catalog.categories", "commerce.catalog.attributes", "commerce.catalog.attribute_sets", "commerce.catalog.products", "commerce.catalog.reviews"],
            "commerce.orders": ["commerce.orders.orders", "commerce.orders.customers", "commerce.orders.cart", "commerce.orders.abandoned_cart", "commerce.orders.coupons", "commerce.orders.payments", "commerce.orders.shipping", "commerce.orders.returns", "commerce.orders.wishlist"],
            "commerce.inventory": ["commerce.inventory.stock", "commerce.inventory.warehouses"],
            "commerce.finance": ["commerce.finance.invoices", "commerce.finance.tax_rules"],
        },
    },
    "hotel": {
        "label": "Hotel",
        "status": "ready",
        # Missing choices only: explicit saved On/Off always wins. This is the
        # allocation registry, not an entitlement or user-permission grant.
        "essentials": {
            "version": "hotel-essentials/v1",
            "modules": ["hotel.properties", "hotel.reservations", "hotel.finance"],
            "features": ["hotel.properties.rooms", "hotel.properties.room_types",
                         "hotel.reservations.bookings", "hotel.reservations.guests",
                         "hotel.reservations.availability", "hotel.reservations.booking_sources",
                         "hotel.finance.stay_invoices", "hotel.finance.payments", "hotel.finance.pricing_rules"],
        },
        "modules": {
            "hotel.properties": ["hotel.properties.rooms", "hotel.properties.room_types", "hotel.properties.hotel_amenities", "hotel.properties.room_amenities", "hotel.properties.meal_plans"],
            "hotel.reservations": ["hotel.reservations.bookings", "hotel.reservations.guests", "hotel.reservations.booking_sources", "hotel.reservations.availability"],
            "hotel.operations": ["hotel.operations.housekeeping", "hotel.operations.maintenance", "hotel.operations.staff"],
            "hotel.nearby": ["hotel.nearby.places"],
            "hotel.kitchen": ["hotel.kitchen.menu", "hotel.kitchen.orders", "hotel.kitchen.order_invoices", "hotel.kitchen.settings"],
            "hotel.finance": ["hotel.finance.stay_invoices", "hotel.finance.payments", "hotel.finance.pricing_rules"],
            "hotel.analytics": ["hotel.analytics.bookings", "hotel.analytics.stay_revenue"],
            "hotel.rate_benchmarking": ["hotel.rate_benchmarking.competitive_rates"],
        },
    },
    "travel": {
        "label": "Travel",
        "status": "ready",
        "modules": {
            "travel.packages": ["travel.packages.packages", "travel.packages.departures", "travel.packages.locations", "travel.packages.day_types", "travel.packages.hotel_accommodations"],
            "travel.bookings": ["travel.bookings.enquiries", "travel.bookings.bookings", "travel.bookings.customers"],
            "travel.transfers": ["travel.transfers.catalog", "travel.transfers.associations"],
            "travel.hotel_allocations": ["travel.hotel_allocations.supplier_stays", "travel.hotel_allocations.reservations"],
            "travel.finance": ["travel.finance.invoices", "travel.finance.invoice_settings"],
            "travel.analytics": ["travel.analytics.bookings", "travel.analytics.invoice_revenue"],
        },
    },
    "rental": {
        "label": "Rental",
        "status": "ready",
        "modules": {
            "rental.fleet": ["rental.fleet.vehicles", "rental.fleet.categories"],
            "rental.availability": ["rental.availability.calendar", "rental.availability.rates"],
            "rental.bookings": ["rental.bookings.quotes", "rental.bookings.bookings"],
            "rental.operations": ["rental.operations.handover", "rental.operations.returns", "rental.operations.inspections"],
            "rental.finance": ["rental.finance.deposits", "rental.finance.charges", "rental.finance.settlement"],
            "rental.analytics": ["rental.analytics.overview"],
        },
    },
    "real_estate": {
        "label": "Real Estate",
        "status": "partial",
        "reason": "Definition exists, but Workspace handlers are not complete for every feature.",
        "modules": {
            "real_estate.properties": ["real_estate.properties.projects", "real_estate.properties.listings"],
            "real_estate.crm": ["real_estate.crm.leads", "real_estate.crm.visits"],
            "real_estate.analytics": ["real_estate.analytics.overview"],
        },
    },
    "clinic": {
        "label": "Hospital / Clinic",
        "status": "ready",
        "modules": {
            "clinic.appointments": ["clinic.appointments.queue", "clinic.appointments.bookings"],
            "clinic.patients": ["clinic.patients.directory", "clinic.patients.history"],
            "clinic.tests": ["clinic.tests.catalog", "clinic.tests.orders"],
            "clinic.medicines": ["clinic.medicines.inventory", "clinic.medicines.prescriptions"],
            "clinic.management": ["clinic.management.doctors", "clinic.management.departments", "clinic.management.beds", "clinic.management.settings"],
        },
    },
}
FINANCE_APPS = {
    "finance": ["finance.register", "finance.hotel_projection", "finance.insights"],
    "expenses": ["expenses.history", "expenses.capture"],
    "accounting": ["accounting.ledger"],
}
SHARED = {
    "qr.workspace": ["qr.pages", "qr.analytics", "qr.placements", "qr.passes"],
    **{name + ".workspace": features for name, features in FINANCE_APPS.items()},
    "map.workspace": ["map.directions", "map.nearby", "map.3d"],
    "appointments.workspace": ["appointments.booking"],
    "discounts.workspace": ["discounts.coupons", "discounts.manual"],
    "restaurant.workspace": ["restaurant.menu", "restaurant.orders", "restaurant.tables"],
    "branding.workspace": ["presence.branding"],
    "cms.workspace": ["cms.website", "cms.blogs", "cms.forms", "cms.testimonials", "cms.projects", "cms.seo"],
    "growth.workspace": ["growth.studio", "growth.social_calendar"],
    "events.workspace": ["events.schedule", "events.menu", "events.passes", "events.publishing"],
    "laundry.workspace": ["laundry.catalog", "laundry.orders", "laundry.processing", "laundry.delivery", "laundry.contracts"],
    "crm.workspace": [],
    "media.workspace": ["media.assets"],
}
MODULE_DEFINITIONS = {
    **{name + ".workspace": {"label": name.title(), "group": "Shared business tools", "owner": name,
    "qr.workspace": {"label":"QR & Smart Links", "group":"Shared business tools", "owner":"qr", "applicability":["*"], "controlKind":"shared-module"},
        "applicability": ["*"], "controlKind": "shared-module"} for name in FINANCE_APPS},
    "map.workspace": {"label":"Business Map", "group":"Presence", "owner":"presence", "applicability":["*"], "controlKind":"shared-module"},
    "appointments.workspace": {"label": "Appointments", "group": "Shared business tools", "owner": "appointments", "applicability": ["*"], "controlKind": "shared-module"},
    "discounts.workspace": {"label": "Coupons & discounts", "group": "Shared business tools", "owner": "discounts", "applicability": ["*"], "controlKind": "shared-module"},
    "restaurant.workspace": {"label": "Restaurant", "group": "Shared business tools", "owner": "restaurant", "applicability": ["*"], "controlKind": "shared-module"},
    "branding.workspace": {"label": "Branding", "group": "Presence", "owner": "presence", "applicability": ["*"], "controlKind": "shared-module"},
    "cms.workspace": {"label": "Website CMS", "group": "Presence", "owner": "presence", "applicability": ["*"], "controlKind": "shared-module"},
    "growth.workspace": {"label": "Growth Studio", "group": "Presence", "owner": "presence", "applicability": ["*"], "controlKind": "shared-module"},
    "events.workspace": {"label": "Events", "group": "Shared business tools", "owner": "events", "applicability": ["*"], "controlKind": "shared-module"},
    "laundry.workspace": {"label": "Laundry operations", "group": "Shared business tools", "owner": "laundry", "applicability": ["*"], "controlKind": "shared-module"},
    "crm.workspace": {"label": "CRM · Contacts", "group": "Shared business tools", "owner": "crm", "applicability": ["*"], "controlKind": "shared-module"},
    "media.workspace": {"label": "Media Library", "group": "Shared business tools", "owner": "media", "applicability": ["*"], "controlKind": "shared-module"},
}
SETTINGS_BINDINGS = {
    "appointments.workspace": {
        "label": "Appointment settings", "feature": "appointments.booking",
    "qr.workspace": {"label":"QR settings", "feature":"qr.pages", "readPermission":"qr.read", "managePermission":"qr.manage", "destination":"qr/settings", "state":"ready"},
        "readPermission": "appointments.read", "managePermission": "appointments.settings.manage",
        "destination": "appointments/settings", "state": "ready",
        "reason": "Business-scoped services, scheduling, intake questions and governed email preferences. CMS is optional.",
    },
    "hotel.properties": {
        "label": "Hotel business settings", "feature": "hotel.properties.rooms",
        "readPermission": "hotel.properties.read", "managePermission": "hotel.properties.manage",
        "destination": "settings", "state": "ready",
        "reason": "Property-scoped rooms, types, separate hotel/room amenities and meal plans.",
    },
    "hotel.reservations": {
        "label": "Reservation settings", "feature": "hotel.reservations.booking_sources",
        "readPermission": "hotel.reservations.read", "managePermission": "hotel.properties.manage",
        "destination": "settings/booking-sources", "state": "ready",
        "reason": "Property-scoped booking origins; walk-in remains an origin, not a check-in method.",
    },
    "hotel.finance": {
        "label": "Hotel pricing settings", "feature": "hotel.finance.pricing_rules",
        "readPermission": "hotel.finance.read", "managePermission": "hotel.finance.manage",
        "destination": "settings/pricing-rules", "state": "ready",
        "reason": "Property-scoped pricing rules; stay invoices remain operational records.",
    },
    "commerce.inventory": {
        "label": "Inventory settings",
        "feature": "commerce.inventory.stock",
        "readPermission": "commerce.inventory.read",
        "managePermission": "commerce.inventory.manage",
        "destination": None,
        "state": "unsupported",
        "reason": "Warehouse and stock APIs exist, but Workspace has no governed inventory-settings destination yet.",
    },
    "hotel.kitchen": {
        "label": "Restaurant billing settings (legacy Hotel access)",
        "feature": "hotel.kitchen.settings",
        "readPermission": "hotel.finance.read",
        "managePermission": "hotel.finance.manage",
        "destination": "kitchen/settings",
        "state": "ready",
        "reason": "Property-scoped food invoice and order-numbering settings; stay invoice settings remain separate.",
    },
    "travel.packages": {
        "label": "Travel catalogue settings", "feature": "travel.packages.locations",
        "readPermission": "travel.packages.read", "managePermission": "travel.packages.manage",
        "destination": "settings/travel-catalog", "state": "ready",
        "reason": "Tenant-scoped locations and day types used by packages and departures.",
    },
    "travel.finance": {
        "label": "Travel invoice settings", "feature": "travel.finance.invoice_settings",
        "readPermission": "travel.finance.read", "managePermission": "travel.finance.manage",
        "destination": "settings/travel-finance", "state": "ready",
        "reason": "Tenant-scoped invoice numbering and presentation settings; invoice records stay under billing.",
    },
    "travel.hotel_allocations": {
        "label": "Hotel supply settings", "feature": "travel.hotel_allocations.supplier_stays",
        "readPermission": "travel.bookings.read", "managePermission": "travel.bookings.manage",
        "destination": None, "state": "unsupported",
        "reason": "Supplier stays and hotel reservations are booking operations; no independent settings contract exists.",
    },
    "hotel.nearby": {
        "label": "Nearby places settings", "feature": "hotel.nearby.places",
        "readPermission": "hotel.properties.read", "managePermission": "hotel.properties.manage",
        "destination": None, "state": "unsupported",
        "reason": "The property-scoped Nearby Places API exists; a dedicated Workspace settings page is not yet connected.",
    },
    "travel.transfers": {
        "label": "Travel transport settings", "feature": "travel.transfers.catalog",
        "readPermission": "travel.packages.read", "managePermission": "travel.packages.manage",
        "destination": "settings/travel-transport", "state": "ready",
        "reason": "Agency-managed transport fleet, routes, capacity and per-trip/day/km rates.",
    },
    "rental.fleet": {
        "label": "Rental business settings", "feature": "rental.fleet.vehicles",
        "readPermission": "rental.fleet.read", "managePermission": "rental.fleet.manage",
        "destination": "settings/rental", "state": "ready",
        "reason": "Flexible Rental business types, custom titles, menu ordering/toggles, pricing units, categories and custom fields.",
    },
    "clinic.management": {
        "label": "Clinic & Hospital settings", "feature": "clinic.management.settings",
        "readPermission": "clinic.management.read", "managePermission": "clinic.management.manage",
        "destination": "settings/clinic", "state": "ready",
        "reason": "Facility type, departments, doctor schedules, beds/wards, token prefix and billing defaults.",
    },
    "laundry.workspace": {
        "label": "Laundry settings", "feature": "laundry.catalog",
        "readPermission": "laundry.catalog.read", "managePermission": "laundry.settings.manage",
        "destination": "laundry", "state": "ready",
        "reason": "Business-scoped services, rates and optional order, processing, delivery and contract workflows.",
    },
}
FEATURE_DEFINITIONS = {
    "map.directions": {"label":"Directions"},
    "map.nearby": {"label":"Nearby places"},
    "map.3d": {"label":"3D view"},
    "appointments.booking": {"label": "Appointment booking", "module": "appointments.workspace", "owner": "appointments"},
    "discounts.coupons": {"label": "Coupon codes"},
    "discounts.manual": {"label": "Permission-controlled manual discounts"},
    "restaurant.menu": {"label": "Restaurant menu & photos"},
    "restaurant.orders": {"label": "Restaurant orders"},
    "restaurant.tables": {"label": "Tables & seating areas"},
    "presence.branding": {"label": "Brand identity"},
    "cms.website": {"label": "Pages and publishing"},
    "cms.blogs": {"label": "Blogs & categories"},
    "cms.forms": {"label": "Forms"},
    "cms.testimonials": {"label": "Testimonials"},
    "cms.projects": {"label": "Portfolio / Projects"},
    "cms.seo": {"label": "SEO"},
    "growth.studio": {"label": "Growth workspace"},
    "growth.social_calendar": {"label": "Social calendar"},
    "media.assets": {"label": "Business-owned assets"},
    "laundry.catalog": {"label": "Items, services and piece/kg/express rates"},
    "laundry.orders": {"label": "Orders, receipts, due dates, condition photos, tags and partial handover"},
    "laundry.processing": {"label": "Batches, machines, staff, QC and rewash"},
    "laundry.delivery": {"label": "Pickup/delivery slots, routes and rider confirmation"},
    "laundry.contracts": {"label": "Bulk contracts, customer rates, linen counts and monthly billing"},
    "commerce.orders.cart": {"label": "Cart & checkout"},
    "commerce.orders.abandoned_cart": {"label": "Abandoned cart recovery"},
    "commerce.orders.coupons": {"label": "Coupons & promos"},
    "commerce.orders.payments": {"label": "Payments"},
    "commerce.orders.shipping": {"label": "Shipping & fulfillment"},
    "commerce.orders.returns": {"label": "Returns & refunds"},
    "commerce.orders.wishlist": {"label": "Wishlist"},
}
OPERATIONAL_ACTIONS = {
    "commerce.catalog": [
        {"key": "commerce.wholesale", "label": "Wholesale pricing", "kind": "capability candidate", "authority": "Business capability policy; approval required", "assignmentControl": False},
        {"key": "commerce.reviews", "label": "Product reviews", "kind": "capability candidate", "authority": "Business capability policy", "assignmentControl": False},
    ],
    "commerce.orders": [
        {"key": "commerce.checkout", "label": "Cart and checkout", "kind": "included capability", "authority": "Commerce capability policy and checkout release gate", "assignmentControl": False},
        {"key": "commerce.coupons", "label": "Coupons", "kind": "operational capability", "authority": "Commerce capability policy", "assignmentControl": False},
        {"key": "commerce.customer-accounts", "label": "Customer accounts", "kind": "capability candidate", "authority": "Commerce capability policy", "assignmentControl": False},
        {"key": "commerce.wishlist", "label": "Wishlist", "kind": "capability candidate", "authority": "Commerce capability policy", "assignmentControl": False},
        {"key": "commerce.payments", "label": "Payment provider", "kind": "provider selection", "authority": "Configured provider credentials plus checkout policy", "assignmentControl": False},
    ],
    "crm.workspace": [
        {"key": "crm.views", "label": "Contacts, Companies, Staff and Groups", "kind": "record views", "authority": "business.crm.read", "assignmentControl": False},
        {"key": "crm.stages", "label": "Lifecycle / sales stage", "kind": "record property", "authority": "business.crm.manage", "assignmentControl": False},
        {"key": "crm.custom_categories", "label": "Manage custom categories", "kind": "organization action", "authority": "business.crm.manage", "assignmentControl": False},
        {"key": "crm.bulk_import", "label": "Import contacts and companies", "kind": "ingestion action", "authority": "business.crm.import + commercial entitlement + quota + idempotency key", "assignmentControl": False},
        {"key": "crm.export", "label": "Export filtered contacts and companies", "kind": "read action", "authority": "business.crm.read", "assignmentControl": False},
        {"key": "crm.analytics", "label": "CRM analytics", "kind": "read projection", "authority": "business.crm.read + owning source permissions for domain metrics", "assignmentControl": False},
        {"key": "crm.staff_access", "label": "Staff login access", "kind": "Access handoff", "authority": "CRM read/manage + canonical Access manager authority", "assignmentControl": False},
    ],
}
FEATURE_ALIASES = {
    "cms.website": ["presence.website_cms"],
    "growth.studio": ["presence.growth_studio"],
}
RETIRED_MODULES = {"presence.workspace"}
MODULE_DEPENDENCIES = {
    "commerce.inventory": ["commerce.catalog"],
    "hotel.kitchen": ["hotel.operations", "hotel.finance"],
    "hotel.nearby": ["hotel.properties"],
    "travel.transfers": ["travel.packages", "travel.bookings"],
    "travel.hotel_allocations": ["travel.bookings"],
    "hotel.rate_benchmarking": ["hotel.analytics", "hotel.finance"],
}
FEATURE_DEPENDENCIES = {
    "commerce.orders.abandoned_cart": ["commerce.orders.cart"],
    "commerce.orders.payments": ["commerce.orders.cart"],
    "commerce.orders.shipping": ["commerce.orders.orders"],
    "commerce.orders.returns": ["commerce.orders.orders"],
    "hotel.kitchen.order_invoices": ["hotel.kitchen.orders"],
    "hotel.reservations.availability": ["hotel.reservations.bookings"],
}
ADDON_PRICING = {
    "commerce.inventory": {"status": "not-configured", "amountMinor": None, "currency": None, "billingInterval": None, "source": "no-governed-commercial-catalog-match"},
    "hotel.kitchen": {"status": "not-configured", "amountMinor": None, "currency": None, "billingInterval": None, "source": "no-governed-commercial-catalog-match"},
    "hotel.nearby": {"status": "not-configured", "amountMinor": None, "currency": None, "billingInterval": None, "source": "no-governed-commercial-catalog-match"},
    "hotel.rate_benchmarking": {"status": "not-configured", "amountMinor": None, "currency": None, "billingInterval": None, "source": "no-governed-commercial-catalog-match"},
}

ONBOARDING_PRESETS = {
 "hotel.full_service": {"label":"Full-service Hotel","description":"Starting selection for a staffed property with operations, finance and the original Hotel Restaurant setup.","vertical":"hotel","modules":["hotel.properties","hotel.reservations","hotel.operations","hotel.finance","hotel.kitchen"],"features":"all-selected-modules"},
 "hotel.independent_stay": {"label":"Independent / holiday stay","description":"Starting selection for rooms, reservations and pricing without the Restaurant add-on.","vertical":"hotel","modules":["hotel.properties","hotel.reservations","hotel.finance"],"features":"all-selected-modules"},
}
ANALYTICS_PROVIDER_DEFAULT = {"state":"unavailable","module":None,"source":None,"scope":"selected business","reason":"No certified vertical analytics provider is registered."}
ANALYTICS_PROVIDERS = {
 "hotel":{"state":"ready","module":"hotel.analytics","source":"GET /hotel/reports/bookings","scope":"selected property","metrics":["in-range stays","arrivals","departures","committed room-nights","pending room-nights"]},
 "travel":{"state":"ready","module":"travel.analytics","source":"GET /travel/analytics/overview","scope":"selected business","metrics":["created bookings","departures"]},
 "commerce":{"state":"unavailable","module":None,"source":None,"scope":"selected business","reason":"No allocation-governed Commerce analytics provider is registered in this Hotel/Travel slice."},
 "cms":{"state":"unavailable","module":None,"source":None,"scope":"selected business","reason":"Shared Overall Business Analytics remains independent; no CMS-specific provider is registered."},
 "real_estate":{"state":"unavailable","module":None,"source":None,"scope":"selected business","reason":"Definitions exist but no certified provider is registered."},
}

def analytics_provider(vertical:str)->dict:
 return {"id":f"analytics.{vertical}","vertical":vertical,**ANALYTICS_PROVIDER_DEFAULT,**ANALYTICS_PROVIDERS.get(vertical,{})}

def _definitions():
 definitions=dict(MODULE_DEFINITIONS)
 for vertical,value in VERTICALS.items():
  for module in value['modules']:
   definitions[module]={
    'label':'Restaurant (legacy Hotel access)' if module == 'hotel.kitchen' else module.replace('.', ' · ').replace('_',' ').title(), 'group':value['label'],
    'owner':vertical,'applicability':[vertical],
    'controlKind':'optional-add-on' if module in {'commerce.inventory','hotel.kitchen','hotel.nearby','hotel.rate_benchmarking'} else 'vertical-module',
   }
 for key,value in definitions.items():value['prerequisites']=MODULE_DEPENDENCIES.get(key,[])
 for key,value in definitions.items():value['settings']=SETTINGS_BINDINGS.get(key)
 for key,value in definitions.items():
  value['tags']=[f"owner:{value['owner']}",f"kind:{value['controlKind']}",*[f'applicable:{scope}' for scope in value['applicability']]]
 return definitions

def _feature_definitions():
 definitions=dict(FEATURE_DEFINITIONS)
 owners={feature:module for vertical in VERTICALS.values() for module,features in vertical['modules'].items() for feature in features}
 owners.update({feature:module for module,features in SHARED.items() for feature in features})
 for feature,owner in owners.items():
  if owner=='hotel.kitchen':
   definitions[feature]={'label':'Restaurant · '+feature.rsplit('.',1)[-1].replace('_',' ').title()}
  definitions[feature]={**definitions.get(feature,{'label':feature.replace('.', ' · ').replace('_',' ').title()}),'owner':owner,'controlKind':'capability'}
 return definitions

def _validate_catalog():
 definitions=_definitions();all_modules=set(definitions)
 listed=[module for vertical in VERTICALS.values() for module in vertical['modules']]+list(SHARED)
 if len(listed)!=len(set(listed)):raise RuntimeError('Allocation catalog contains duplicate module IDs.')
 features=[feature for vertical in VERTICALS.values() for values in vertical['modules'].values() for feature in values]+[feature for values in SHARED.values() for feature in values]
 if len(features)!=len(set(features)):raise RuntimeError('A capability has more than one owning module.')
 for module,definition in definitions.items():
  if not definition.get('owner') or not definition.get('applicability'):raise RuntimeError(f'{module} lacks owner or applicability.')
  if any(parent not in all_modules for parent in definition.get('prerequisites',[])):raise RuntimeError(f'{module} has an unknown prerequisite.')
 for module,binding in SETTINGS_BINDINGS.items():
  if module not in all_modules:raise RuntimeError(f'{module} settings binding has no owning module.')
  if binding.get('feature') not in _feature_definitions():raise RuntimeError(f'{module} settings binding has an unknown feature.')
  if binding.get('state')=='ready' and not binding.get('destination'):raise RuntimeError(f'{module} ready settings binding has no destination.')
 visiting=set();visited=set()
 def walk(node):
  if node in visiting:raise RuntimeError('Allocation module dependency cycle detected.')
  if node in visited:return
  visiting.add(node)
  for parent in MODULE_DEPENDENCIES.get(node,[]):walk(parent)
  visiting.remove(node);visited.add(node)
 for module in all_modules:walk(module)
 return True
PRESETS={
 'normal': {'team_members':5,'monthly_records':2500,'media_storage_mb':2048,'managed_pages':25,'catalog_products':500,'managed_properties':1,'active_packages':50},
 'mid': {'team_members':20,'monthly_records':25000,'media_storage_mb':10240,'managed_pages':100,'catalog_products':5000,'managed_properties':10,'active_packages':500},
 'full': {'team_members':100,'monthly_records':250000,'media_storage_mb':102400,'managed_pages':1000,'catalog_products':50000,'managed_properties':100,'active_packages':5000},
}
QUOTA_SUPPORT={
 'team_members': {'scope':'shared','enforcement':'stored-account-override; enforcement-not-verified'},
 'monthly_records': {'scope':'shared','enforcement':'not-yet-metered'},
 'media_storage_mb': {'scope':'shared','enforcement':'not-yet-metered'},
 'crm_contacts': {'scope':'shared','enforcement':'atomic-contact-writes-and-imports'},
 'managed_pages': {'scope':'cms','enforcement':'stored-policy-limit; enforcement-not-verified'},
 'catalog_products': {'scope':'commerce','enforcement':'stored-policy-limit; enforcement-not-verified'},
 'managed_properties': {'scope':'hotel','enforcement':'stored-policy-limit; enforcement-not-verified'},
 'active_packages': {'scope':'travel','enforcement':'stored-policy-limit; enforcement-not-verified'},
}
FEATURE_SUPPORT={
 'media.assets': {'state':'enforced','reason':'Business media routes require the shared Media module and media read/manage permission. Storage limits remain unenforced until an authoritative meter is connected.'},
 'commerce.catalog.products': {'state':'enforced','reason':'Commerce product routes enforce allocation plus capability and permission.'},
 'hotel.kitchen.menu': {'state':'enforced','reason':'Hotel Restaurant reads enforce allocation plus Hotel activation and permission.'},
 'hotel.properties.rooms': {'state':'enforced','reason':'Hotel room routes enforce the saved module and feature after business and user permission checks.'},
 'hotel.properties.room_types': {'state':'enforced','reason':'Hotel room-type and settings routes enforce the saved module and feature after business and user permission checks.'},
 'hotel.properties.hotel_amenities': {'state':'enforced','reason':'Hotel amenity routes enforce the saved business feature.'},
 'hotel.properties.room_amenities': {'state':'enforced','reason':'Room amenity settings enforce the saved Hotel business feature.'},
 'hotel.reservations.bookings': {'state':'enforced','reason':'Hotel booking routes enforce the saved Reservations module and feature after business and user permission checks.'},
 'hotel.reservations.booking_sources': {'state':'enforced','reason':'Booking-source routes enforce the saved Reservations feature; walk-in is an origin, not a check-in method.'},
 'hotel.nearby.places': {'state':'enforced','reason':'Nearby-place routes enforce the optional property-scoped add-on. Legacy businesses retain their historical switch until migrated.'},
 'hotel.kitchen.order_invoices': {'state':'enforced','reason':'Property-scoped Restaurant invoice reads require this feature and include only proven Restaurant order sources.'},
 'hotel.kitchen.settings': {'state':'enforced','reason':'Restaurant billing settings reads require this feature and Hotel finance read access.'},
 'hotel.finance.stay_invoices': {'state':'enforced','reason':'Stay-invoice routes enforce Hotel Finance independently from Restaurant order invoices.'},
 'hotel.finance.pricing_rules': {'state':'enforced','reason':'Property pricing and pricing-rule routes enforce Hotel Finance and its feature.'},
 'travel.packages.packages': {'state':'enforced','reason':'Travel package routes enforce the saved tenant-scoped module and feature after user permission checks.'},
 'travel.packages.locations': {'state':'enforced','reason':'Travel locations and day-type catalogue routes enforce the saved package catalogue feature.'},
 'travel.packages.hotel_accommodations': {'state':'enforced','reason':'Travel hotel catalogue references are tenant-scoped supplier data and do not grant Hotel tenant or staff access.'},
 'travel.bookings.bookings': {'state':'enforced','reason':'Travel booking routes enforce the saved Bookings module and feature after user permission checks.'},
 'travel.transfers.catalog': {'state':'enforced','reason':'The Travel transfer catalogue is allocation-gated and stores pickup/drop-off association data; it is not a dispatch service.'},
 'travel.transfers.associations': {'state':'package-associated','reason':'Packages already retain transfer references and itinerary transfer associations. A dedicated Hotel-reservation transfer endpoint is not yet available.'},
 'travel.hotel_allocations.supplier_stays': {'state':'enforced','reason':'Supplier-stay and Hotel allocation routes require the optional add-on plus Travel booking permission.'},
 'travel.hotel_allocations.reservations': {'state':'definition-only','reason':'Dynamic operated-room allocation exists only for a mixed Hotel + Travel business with separate Hotel authority; standard Travel accommodation uses supplier stays.'},
 'travel.finance.invoices': {'state':'enforced','reason':'Travel invoice and ledger routes enforce Travel Finance independently from Hotel stay and Restaurant order invoices.'},
 'travel.finance.invoice_settings': {'state':'enforced','reason':'Travel invoice-settings routes enforce the saved Finance feature and finance permission.'},
 'hotel.analytics.bookings': {'state':'enforced','reason':'Property-scoped Hotel booking reports require Hotel Analytics assignment and reservation read permission.'},
 'hotel.analytics.stay_revenue': {'state':'data-limited','reason':'Stay revenue is reported separately from Restaurant order revenue and is unavailable when invoice evidence is absent.'},
 'hotel.rate_benchmarking.competitive_rates': {'state':'enforced','reason':'Property-private, manually sourced comparable public rates; never an automatic pricing feed or repricing authority.'},
 'travel.analytics.bookings': {'state':'enforced','reason':'Tenant-scoped Travel booking analytics distinguish created bookings from departure dates.'},
 'travel.analytics.invoice_revenue': {'state':'data-limited','reason':'Invoice totals are separate from payments and remain unavailable when authoritative invoice evidence is absent.'},
}

def preset_quotas(packs, preset):
 return {key:value for key,value in PRESETS[preset].items() if QUOTA_SUPPORT[key]['scope']=='shared' or QUOTA_SUPPORT[key]['scope'] in packs}

def catalog():
    _validate_catalog()
    return {
        "contractVersion": CATALOG_VERSION,
        "source": "Business API registered allocation catalog",
        "verticals": [{"key": key, **value} for key, value in VERTICALS.items()],
        "sharedModules": SHARED,
        "moduleDefinitions": _definitions(),
        "featureDefinitions": _feature_definitions(),
        "operationalActions": OPERATIONAL_ACTIONS,
        "moduleDependencies": MODULE_DEPENDENCIES,
        "featureDependencies": FEATURE_DEPENDENCIES,
        "addOnPricing": ADDON_PRICING,
        "settingsBindings": SETTINGS_BINDINGS,
        "presets": PRESETS,
        "quotaSupport": QUOTA_SUPPORT,
        "featureSupport": FEATURE_SUPPORT,
        "onboardingPresets": ONBOARDING_PRESETS,
        "analyticsProviders": {key:analytics_provider(key) for key in VERTICALS},
        "analyticsProviderDefault": ANALYTICS_PROVIDER_DEFAULT,
        "semantics": {
            "assignment": "Controls business availability; it never grants a person permission.",
            "enabled": "An assigned feature may still require operational configuration or activation.",
            "usage": "Unknown unless an authoritative meter reports consumption.",
            "shared": "Presence is a navigation group, not an entitlement. Branding, Website CMS and Growth Studio each have one independent module control available across verticals.",
            "aliases": "Retired keys are read as evidence only. They do not create a new grant or revoke an existing module; conflicting values require an explicit save to resolve.",
        },
        "notes": [
            "Assignment does not grant user permissions.",
            "Usage is unknown where no authoritative meter exists.",
            "Restaurant invoices are Hotel order invoices; assignment does not issue a fiscal invoice.",
        ],
    }

def _legacy(tenant):
 raw_packs=list(dict.fromkeys(str(tenant.vertical_packs or 'portfolio').replace(',',' ').split()))
 packs=list(dict.fromkeys(VERTICAL_ALIASES.get(pack,pack) for pack in raw_packs))
 primary=packs[0] if packs else 'portfolio'
 # Every published catalogue entry needs an explicit projection, including
 # unknown choices on businesses that predate the allocation table.
 modules={key:None for key in SHARED}
 modules.update({key:True for pack in packs for key in VERTICALS.get(pack,{}).get('modules',{})})
 modules.update({"crm.workspace":True,"media.workspace":True,"branding.workspace":None,"cms.workspace":True,"growth.workspace":True if primary=='portfolio' else None})
 features={f:None for pack in packs for values in VERTICALS.get(pack,{}).get('modules',{}).values() for f in values}
 features.update({feature:None for values in SHARED.values() for feature in values})
 evidence={key:'derived-from-legacy-pack' for key in modules}|{key:'unknown' for key in features}
 # A legacy flag is positive evidence only; an absent flag is not an Off choice.
 flags=set(tenant.feature_flags or [])
 for key in features:
  if key in flags or any(alias in flags for alias in FEATURE_ALIASES.get(key, [])):
   features[key]=True;evidence[key]='legacy-feature-flag'
 if primary=='portfolio':
  modules['appointments.workspace']=True;features['appointments.booking']=True
  evidence['appointments.workspace']='portfolio-default';evidence['appointments.booking']='portfolio-default'
 return {'revision':0,'primaryVertical':primary,'assignedPacks':packs,'modules':modules,'features':features,'usagePreset':'normal','quotas':{},'compatibility':'legacy-tenant-fields','evidence':evidence,'legacyControls':{},'migrationConflicts':[]}

def _project_saved(row):
 raw_modules,raw_features=dict(row.modules_json or {}),dict(row.features_json or {})
 raw_packs=list(row.assigned_packs_json or [])
 packs=list(dict.fromkeys(VERTICAL_ALIASES.get(pack,pack) for pack in raw_packs)) or ['portfolio']
 primary=VERTICAL_ALIASES.get(row.primary_vertical,row.primary_vertical) or 'portfolio'
 module_keys={key for pack in packs for key in VERTICALS.get(pack,{}).get('modules',{})}|set(SHARED)
 feature_keys={feature for pack in packs for values in VERTICALS.get(pack,{}).get('modules',{}).values() for feature in values}|{feature for values in SHARED.values() for feature in values}
 modules={key:raw_modules[key] if key in raw_modules else None for key in module_keys}
 if 'media.workspace' not in raw_modules:
  modules['media.workspace']=True
 features={};evidence={};conflicts=[]
 for key,value in modules.items():evidence[key]='explicit' if key in raw_modules else 'unknown'
 if 'media.workspace' not in raw_modules:evidence['media.workspace']='compatibility-baseline'
 for key in feature_keys:
  direct=raw_features.get(key) if key in raw_features else None
  aliases={alias:raw_features[alias] for alias in FEATURE_ALIASES.get(key,[]) if alias in raw_features}
  values=set(aliases.values())
  if key in raw_features and any(value!=direct for value in aliases.values()):
   conflicts.append({'control':key,'canonical':direct,'aliases':aliases,'reason':'Canonical and retired controls disagree.'})
  elif key not in raw_features and len(values)>1:
   conflicts.append({'control':key,'canonical':None,'aliases':aliases,'reason':'Retired controls disagree with each other.'})
  if key in raw_features:features[key]=direct;evidence[key]='explicit'
  elif len(values)==1:features[key]=next(iter(values));evidence[key]='legacy-alias'
  else:features[key]=None;evidence[key]='unknown'
 for module,children in SHARED.items():
  if modules[module] is None:
   known=[features[child] for child in children if features.get(child) is not None]
   if any(value is True for value in known):modules[module]=True;evidence[module]='derived-from-legacy-feature'
   elif known and len(known)==len(children) and all(value is False for value in known):modules[module]=False;evidence[module]='derived-from-legacy-feature'
 for module,parents in MODULE_DEPENDENCIES.items():
  if modules.get(module) is True and any(modules.get(parent) is not True for parent in parents):
   conflicts.append({'control':module,'canonical':True,'aliases':{},'reason':f'{module} requires '+', '.join(parents)+'.'})
 legacy_modules={key:value for key,value in raw_modules.items() if key not in module_keys}
 # Explicit off always wins. Portfolio's documented default applies only to
 # businesses predating these new keys; public booking still requires setup.
 if primary == 'portfolio':
  if 'appointments.workspace' not in raw_modules:
   modules['appointments.workspace']=True;evidence['appointments.workspace']='portfolio-default'
  if modules.get('appointments.workspace') is True and 'appointments.booking' not in raw_features:
   features['appointments.booking']=True;evidence['appointments.booking']='portfolio-default'
 legacy_features={key:value for key,value in raw_features.items() if key not in feature_keys}
 return {'revision':row.revision,'primaryVertical':primary,'assignedPacks':packs,'modules':modules,'features':features,'usagePreset':row.usage_preset,'quotas':row.quotas_json or {},'compatibility':'allocation-v2' if not legacy_modules and not legacy_features and raw_packs==packs and row.primary_vertical==primary else 'allocation-v1-alias-projection','evidence':evidence,'legacyControls':{'modules':legacy_modules,'features':legacy_features},'migrationConflicts':conflicts}

def serialize(tenant,row):
 base=_legacy(tenant) if row is None else _project_saved(row)
 # A legacy feature flag alone must never enroll a business.
 base["modules"]["map.workspace"]=bool(row and (row.modules_json or {}).get("map.workspace") is True)
 for feature in SHARED["map.workspace"]:
  base["features"][feature]=base["modules"]["map.workspace"] and (row.features_json or {}).get(feature) is True
 # Hotel activation is controlled by its live business switch during rollout.
 hotel='hotel' in base['assignedPacks']
 base['modules']['events.workspace']=hotel or bool(row and (row.modules_json or {}).get('events.workspace') is True)
 for key in SHARED['events.workspace']:
  base['features'][key]=hotel or (base['modules']['events.workspace'] and (row.features_json or {}).get(key) is True)
 for name, keys in FINANCE_APPS.items():
  module=name+'.workspace'
  base['modules'][module]=bool(row and (row.modules_json or {}).get(module) is True)
  for key in keys:
   base['features'][key]=base['modules'][module] and (row.features_json or {}).get(key) is True
 settings=[{'module':module,**binding} for module,binding in SETTINGS_BINDINGS.items() if base['modules'].get(module) is True and (not binding.get('feature') or base['features'].get(binding['feature']) is True)]
 return {'contractVersion':CATALOG_VERSION,'tenantId':str(tenant.id),'slug':tenant.slug,'name':tenant.display_name,**base,'tags':list(row.tags_json or []) if row else [],'settingsBindings':settings,'permissionsSeparate':True,'usage':{key:{'limit':value,'used':None,'state':'usage-unavailable','enforcement':QUOTA_SUPPORT.get(key,{}).get('enforcement','unknown')} for key,value in base['quotas'].items()},'observedAt':datetime.now(UTC).isoformat()}

def business_index(db,search=None,vertical=None,module=None,addon=None,tag=None,state=None,price_status=None):
 vertical=VERTICAL_ALIASES.get(str(vertical or '').strip().lower(),str(vertical or '').strip().lower()) or None
 query=db.query(TenantModel).order_by(TenantModel.display_name,TenantModel.id).limit(1001)
 tenants=query.all()
 if len(tenants)>1000:raise ValueError('Business filter exceeds 1,000 records; narrow the search.')
 rows=[]
 for tenant in tenants:
  item=serialize(tenant,db.get(BusinessAllocationModel,str(tenant.id)))
  modules=item['modules'];assigned=[key for key,value in modules.items() if value is True];unknown=[key for key,value in modules.items() if value is None]
  addons=[key for key in assigned if _definitions().get(key,{}).get('controlKind')=='optional-add-on']
  addon_prices={key:ADDON_PRICING.get(key,{"status":"unknown"}) for key in addons}
  shared=[key for key in assigned if _definitions().get(key,{}).get('controlKind')=='shared-module']
  system_tags=[*[f'vertical:{key}' for key in item['assignedPacks']],*[f'module:{key}' for key in assigned],*[f'add-on:{key}' for key in addons],*[f'shared:{key}' for key in shared],*[f'business:{key}' for key in item['tags']]]
  target=modules.get(module) if module else (True if assigned else None if unknown else False)
  if search and str(search).lower() not in f"{tenant.display_name} {tenant.slug}".lower():continue
  if vertical and vertical not in item['assignedPacks']:continue
  if module and module not in modules:continue
  if addon and addon not in addons:continue
  if price_status and not any(value.get('status')==price_status for value in addon_prices.values()):continue
  if tag and f'business:{str(tag).strip().lower()}' not in system_tags:continue
  if state and {'active':True,'inactive':False,'unknown':None}.get(state,'invalid')!=target:continue
  rows.append({'id':str(tenant.id),'slug':tenant.slug,'display_name':tenant.display_name,'verticals':item['assignedPacks'],'modules':assigned,'unknownModules':unknown,'addOns':addons,'addOnPricing':addon_prices,'sharedModules':shared,'tags':item['tags'],'systemFacets':system_tags})
 facets={'vertical':{},'module':{},'addOn':{},'tag':{},'priceStatus':{},'state':{'active':0,'inactive':0,'unknown':0}}
 for item in rows:
  for key in item['verticals']:facets['vertical'][key]=facets['vertical'].get(key,0)+1
  for key in item['modules']:facets['module'][key]=facets['module'].get(key,0)+1
  for key in item['addOns']:facets['addOn'][key]=facets['addOn'].get(key,0)+1
  for value in item['addOnPricing'].values():
   key=value.get('status','unknown');facets['priceStatus'][key]=facets['priceStatus'].get(key,0)+1
  for key in item['tags']:facets['tag'][key]=facets['tag'].get(key,0)+1
  facets['state']['active' if item['modules'] else 'unknown' if item['unknownModules'] else 'inactive']+=1
 return {'items':rows,'total':len(rows),'facets':facets,'taxonomyVersion':CATALOG_VERSION,'aliases':VERTICAL_ALIASES,'authorizationNote':'Facets describe persisted scope; they never grant access.'}

def event_catalog_access(db):
 from sqlalchemy import inspect
 from app.services.catalog_cache import get_inactive_keys_cached
 # The operational Hotel switch predates installation of the shared catalogue.
 if not inspect(db.connection()).has_table('catalog_modules'):
  return True, set(SHARED['events.workspace'])
 inactive=get_inactive_keys_cached(db)
 return 'events.workspace' not in inactive['modules'], set(SHARED['events.workspace'])-inactive['features']

def read(db,tenant_id):
 tenant=db.get(TenantModel,tenant_id)
 if not tenant: raise LookupError('Business not found.')
 return serialize(tenant,db.get(BusinessAllocationModel,tenant_id))

def require_module(db, tenant_id, key):
 from app.services.catalog_cache import get_inactive_keys_cached
 inactive = get_inactive_keys_cached(db)
 if key in inactive['modules']:
  raise PermissionError(f'{key} is currently inactive in the platform catalog.')
 row=db.get(BusinessAllocationModel,tenant_id) if tenant_id else None
 if row is not None and row.modules_json.get(key) is not True:
  raise PermissionError(f'{key} is not assigned to this business.')
 if row is not None and any(row.modules_json.get(parent) is not True for parent in MODULE_DEPENDENCIES.get(key,[])):
  raise PermissionError(f'{key} is unavailable because its required parent module is not assigned.')
 return None if row is None else True

def require_feature(db, tenant_id, key):
 from app.services.catalog_cache import get_inactive_keys_cached
 inactive = get_inactive_keys_cached(db)
 if str(key).lower() in inactive['features']:
  raise PermissionError(f'{key} is currently inactive in the platform catalog.')
 row=db.get(BusinessAllocationModel,tenant_id) if tenant_id else None
 if row is not None and key in (row.features_json or {}) and row.features_json.get(key) is not True:
  raise PermissionError(f'{key} is not assigned to this business.')
 if row is not None:
  owners=[module for pack in (row.assigned_packs_json or []) for module,features in VERTICALS.get(pack,{}).get('modules',{}).items() if key in features]
  for owner in owners:
   if row.modules_json.get(owner) is not True or any(row.modules_json.get(parent) is not True for parent in MODULE_DEPENDENCIES.get(owner,[])):
    raise PermissionError(f'{key} is unavailable because its module dependency is not assigned.')
 return None if row is None else True

def catalog_from_db(db: Session) -> dict:
 from app.services.catalog_cache import load_db_catalog
 snap = load_db_catalog(db)
 fallback = catalog()
 shared = dict(snap['shared'])
 definitions = dict(snap['moduleDefinitions'])
 choices = dict(snap['featureDefinitions'])
 for app, keys in FINANCE_APPS.items():
  module = app + '.workspace'
  if module in definitions:
   continue
  shared[module] = keys
  definitions[module] = fallback['moduleDefinitions'][module]
  for key in keys:
   choices[key] = fallback['featureDefinitions'][key]
 return {
  **fallback,
  "source": f"PostgreSQL catalog_verticals & catalog_modules (cache: {snap.get('cacheSource')})",
  "verticals": [{"key": key, **value} for key, value in snap["verticals"].items()],
  "sharedModules": shared,
  "moduleDefinitions": definitions,
  "featureDefinitions": choices,
  "inactiveModules": snap["inactiveModules"],
  "inactiveFeatures": snap["inactiveFeatures"],
 }

def save(db,tenant_id,payload,actor):
 _validate_catalog()
 tenant=db.scalar(select(TenantModel).where(TenantModel.id==tenant_id).with_for_update())
 if not tenant: raise LookupError('Business not found.')
 row=db.scalar(select(BusinessAllocationModel).where(BusinessAllocationModel.tenant_id==tenant_id).with_for_update())
 revision=row.revision if row else 0
 if payload.expectedRevision!=revision: raise RuntimeError('Business allocation changed. Reload before saving.')
 allowed=set(VERTICALS); packs=list(dict.fromkeys(payload.assignedPacks))
 if payload.primaryVertical not in packs or any(p not in allowed for p in packs): raise ValueError('Choose a registered primary vertical and assigned packs.')
 module_catalog={key for p in packs for key in VERTICALS[p]['modules']}|set(SHARED)
 # Preserve explicit Events choices when older clients omit the whole family.
 for name, keys in FINANCE_APPS.items():
  module=name+'.workspace'
  if module not in payload.modules and not set(keys).intersection(payload.features):
   payload.modules[module]=bool(row and (row.modules_json or {}).get(module) is True)
   for key in keys:
    payload.features[key]=payload.modules[module] and (row.features_json or {}).get(key) is True
 if 'events.workspace' not in payload.modules and not set(SHARED['events.workspace']).intersection(payload.features):
  payload.modules['events.workspace']=bool(row and row.modules_json.get('events.workspace') is True)
  for key in SHARED['events.workspace']:
   payload.features[key]=payload.modules['events.workspace'] and (row.features_json or {}).get(key) is True
 # Preserve Laundry state when an older allocation client omits the new family.
 if 'laundry.workspace' not in payload.modules and not set(SHARED['laundry.workspace']).intersection(payload.features):
  payload.modules['laundry.workspace']=bool(row and (row.modules_json or {}).get('laundry.workspace') is True)
  for key in SHARED['laundry.workspace']:
   payload.features[key]=payload.modules['laundry.workspace'] and (row.features_json or {}).get(key) is True
 if 'qr.workspace' not in payload.modules and not set(SHARED['qr.workspace']).intersection(payload.features):
  payload.modules['qr.workspace']=bool(row and (row.modules_json or {}).get('qr.workspace') is True)
  for key in SHARED['qr.workspace']:
   payload.features[key]=payload.modules['qr.workspace'] and (row.features_json or {}).get(key) is True
 # Older allocation forms omit the entire map family. Preserve its saved state.
 if 'map.workspace' not in payload.modules and not set(SHARED['map.workspace']).intersection(payload.features):
  payload.modules['map.workspace']=bool(row and (row.modules_json or {}).get('map.workspace') is True)
  for key in SHARED['map.workspace']:
   payload.features[key]=payload.modules['map.workspace'] and (row.features_json or {}).get(key) is True
 if set(payload.modules) != module_catalog: raise ValueError('Account for every module registered for the selected packs.')
 feature_catalog={f for p in packs for values in VERTICALS[p]['modules'].values() for f in values}|{f for values in SHARED.values() for f in values}
 if set(payload.features) != feature_catalog: raise ValueError('Account for every feature registered for the selected modules.')
 feature_owners = {
  module: features
  for pack in packs
  for module, features in VERTICALS[pack]['modules'].items()
 } | SHARED
 for module,enabled in payload.modules.items():
  if not enabled:
   for feature in feature_owners.get(module,[]):
    if payload.features.get(feature): raise ValueError(f'Disable child feature {feature} before disabling {module}.')
 for module,parents in MODULE_DEPENDENCIES.items():
  if payload.modules.get(module) and any(not payload.modules.get(parent) for parent in parents):
   raise ValueError(f'{module} requires '+', '.join(parents)+'.')
 for feature, enabled in payload.features.items():
  if enabled and not any(payload.modules.get(module) for module, children in feature_owners.items() if feature in children):
   raise ValueError(f'Assign a parent module before enabling {feature}.')
 allowed_quotas=set(preset_quotas(packs,payload.usagePreset))
 if payload.modules.get('crm.workspace') is True or 'crm_contacts' in ((row.quotas_json or {}) if row else {}): allowed_quotas.add('crm_contacts')
 if not set(payload.quotas).issubset(allowed_quotas): raise ValueError('A quota does not apply to the selected vertical packs.')
 quotas={**preset_quotas(packs,payload.usagePreset),**payload.quotas}
 if payload.modules.get('qr.workspace') is True and (row is None or (row.modules_json or {}).get('qr.workspace') is not True or (payload.features.get('qr.pages') is True and (row.features_json or {}).get('qr.pages') is not True)):
  from app.db.migrate_qr import ensure_tables
  ensure_tables(db)
 if row is None:
  row=BusinessAllocationModel(tenant_id=tenant_id,revision=1,primary_vertical=payload.primaryVertical,assigned_packs_json=packs,modules_json=payload.modules,features_json=payload.features,usage_preset=payload.usagePreset,quotas_json=quotas,tags_json=payload.tags,updated_by=actor);db.add(row)
 else:
  row.revision+=1;row.primary_vertical=payload.primaryVertical;row.assigned_packs_json=packs;row.modules_json=payload.modules;row.features_json=payload.features;row.usage_preset=payload.usagePreset;row.quotas_json=quotas;row.tags_json=payload.tags;row.updated_by=actor
 tenant.vertical_packs=','.join(packs);tenant.business_type=payload.primaryVertical;tenant.feature_flags=sorted(key for key,value in payload.features.items() if value)
 account=db.scalar(select(CommercialAccountModel).where(CommercialAccountModel.owner_type=='business',CommercialAccountModel.owner_id==tenant_id).with_for_update())
 if account: account.quota_overrides_json=quotas
 create_audit_event(db,tenant_id=tenant_id,actor_user_id=actor,action='platform.business_allocation.updated',subject_type='business_allocation',subject_id=tenant_id,metadata_json={'revision':row.revision,'packs':packs,'preset':payload.usagePreset,'reason':payload.reason})
 db.commit();return serialize(tenant,row)
