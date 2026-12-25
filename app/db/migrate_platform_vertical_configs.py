from __future__ import annotations

import logging
from sqlalchemy import select, inspect
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import PlatformVerticalConfigModel
from app.db.session import get_engine

logger = logging.getLogger(__name__)

INITIAL_VERTICAL_SEEDS = [
    {
        "vertical_key": "portfolio",
        "label": "Portfolio",
        "tagline": "The default business presence profile with Website CMS enabled as a shared module.",
        "industry": "General Business & Professional Presence",
        "business_types": ["Business Portfolio", "Professional Services", "Personal Brand", "General Business"],
        "features": [
            {
                "key": "cms_workspace",
                "category": "Shared Presence",
                "label": "Website & CMS",
                "description": "Pages, navigation, media, forms, SEO and governed publishing.",
                "recommended": True,
                "defaultEnabled": True,
                "required": True,
            }
        ],
        "questions": [],
        "defaults": {"cms_workspace": True},
        "status": "active",
    },
    {
        "vertical_key": "commerce",
        "label": "E-Commerce & Retail",
        "tagline": "Product-led selling with cart, checkout, payments, inventory and delivery.",
        "industry": "Retail & D2C",
        "business_types": [
            "Fashion & Apparel Sales",
            "Footwear & Accessories",
            "Electronics & Gadgets",
            "Beauty, Cosmetics & Skincare",
            "Furniture & Home Living",
            "Grocery, Gourmet & Organic Food",
            "Jewellery & Luxury Goods",
            "Pharmacy & Wellness Products",
            "D2C Brand Store",
            "General Merchandise & Retail",
        ],
        "features": [
            # Category 1: Catalog & Products
            {
                "key": "products_catalog",
                "category": "Catalog & Products",
                "label": "Product Catalog & SKUs",
                "description": "Manage simple and configurable product variants with pricing and images.",
                "recommended": True,
                "defaultEnabled": True,
                "required": True,
            },
            {
                "key": "collections_categories",
                "category": "Catalog & Products",
                "label": "Collections & Categories",
                "description": "Organize items into smart collections, tags, and category hierarchies.",
                "recommended": True,
                "defaultEnabled": True,
                "required": False,
            },
            {
                "key": "media_gallery",
                "category": "Catalog & Products",
                "label": "High-Res Media Gallery",
                "description": "Multi-angle product photos, video embeds, and zoom view.",
                "recommended": True,
                "defaultEnabled": True,
                "required": False,
            },
            {
                "key": "pricing_discounts",
                "category": "Catalog & Products",
                "label": "Pricing & Discount Rules",
                "description": "Sale prices, tiered bulk pricing, and automatic discounts.",
                "recommended": True,
                "defaultEnabled": True,
                "required": False,
            },
            # Category 2: Cart & Checkout
            {
                "key": "smart_cart",
                "category": "Cart & Checkout",
                "label": "Smart Shopping Cart",
                "description": "Side drawer cart with cross-sell suggestions and instant quantity updates.",
                "recommended": True,
                "defaultEnabled": True,
                "required": True,
            },
            {
                "key": "express_checkout",
                "category": "Cart & Checkout",
                "label": "One-Page Checkout",
                "description": "Fast checkout with guest mode and saved addresses.",
                "recommended": True,
                "defaultEnabled": True,
                "required": True,
            },
            {
                "key": "online_payments",
                "category": "Cart & Checkout",
                "label": "Payment Gateways",
                "description": "Accept UPI (GPay, PhonePe), Cards, NetBanking, and Wallets.",
                "recommended": True,
                "defaultEnabled": True,
                "required": True,
            },
            {
                "key": "coupons_promos",
                "category": "Cart & Checkout",
                "label": "Coupons & Promo Codes",
                "description": "Discount coupon codes and cart-level promotional rules.",
                "recommended": True,
                "defaultEnabled": True,
                "required": False,
            },
            # Category 3: Logistics & Fulfillment
            {
                "key": "inventory_stock",
                "category": "Logistics & Fulfillment",
                "label": "Inventory & Warehouse Stock",
                "description": "Real-time stock tracking with low-stock alerts and location tracking.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "shipping_delivery",
                "category": "Logistics & Fulfillment",
                "label": "Shipping & Courier Integration",
                "description": "Automated pincode delivery checks and courier label generation.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "order_tracking",
                "category": "Logistics & Fulfillment",
                "label": "Order Tracking & Alerts",
                "description": "Live delivery tracking link with SMS and WhatsApp status updates.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "returns_refunds",
                "category": "Logistics & Fulfillment",
                "label": "Returns & Exchange Workflows",
                "description": "Customer return requests and reverse pickup coordination.",
                "recommended": True,
                "defaultEnabled": False,
            },
            # Category 4: Customer & Retention
            {
                "key": "customer_accounts",
                "category": "Customer & Retention",
                "label": "Customer Accounts & History",
                "description": "Buyer portal with saved addresses and past order history.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "reviews_ratings",
                "category": "Customer & Retention",
                "label": "Ratings, Reviews & Q&A",
                "description": "Customer photo reviews with star ratings and admin moderation.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "abandoned_cart",
                "category": "Customer & Retention",
                "label": "Abandoned Cart Recovery",
                "description": "Automated WhatsApp and Email reminders for incomplete checkouts.",
                "recommended": False,
                "defaultEnabled": False,
            },
            {
                "key": "wishlist_save",
                "category": "Customer & Retention",
                "label": "Wishlist & Save for Later",
                "description": "Allow shoppers to save favorite items for future purchases.",
                "recommended": True,
                "defaultEnabled": True,
            },
            # Category 5: Operations, Invoicing & Compliance
            {
                "key": "gst_invoicing",
                "category": "Operations & Compliance",
                "label": "GST Invoices & Credit Notes",
                "description": "Automated compliant PDF tax invoices with HSN/SAC codes.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "analytics_reports",
                "category": "Operations & Compliance",
                "label": "Store Analytics & Sales Reports",
                "description": "Real-time revenue, orders, top products, and conversion metrics.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "seo_metadata",
                "category": "Operations & Compliance",
                "label": "Search Visibility & Structured Data",
                "description": "SEO meta tags, OpenGraph previews, and Google rich snippets.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "staff_permissions",
                "category": "Operations & Compliance",
                "label": "Role-based Staff Access",
                "description": "Granular permissions for catalog managers, dispatchers, and accountants.",
                "recommended": True,
                "defaultEnabled": True,
            },
        ],
        "questions": [
            {
                "key": "holdsStock",
                "label": "Do you hold physical stock / inventory?",
                "hint": "Enables inventory tracking, low-stock alerts, and warehouse management.",
                "default": True,
                "dependsOn": "inventory_stock",
            },
            {
                "key": "shipsOrders",
                "label": "Do you ship physical products to customers?",
                "hint": "Enables shipping courier rules, pincode checker, and delivery tracking.",
                "default": True,
                "dependsOn": "shipping_delivery",
            },
            {
                "key": "acceptsCod",
                "label": "Do you provide Cash on Delivery (COD)?",
                "hint": "Prepares COD verification rules, COD extra charges or advance deposit.",
                "default": True,
                "dependsOn": "shipping_delivery",
            },
            {
                "key": "acceptsOnlinePayment",
                "label": "Will customers pay online via UPI, Cards, NetBanking?",
                "hint": "Prepares Razorpay/Cashfree/Stripe payment gateway configuration.",
                "default": True,
                "dependsOn": "online_payments",
            },
            {
                "key": "gstInvoicing",
                "label": "Do you sell in multiple states / need GST-compliant invoices?",
                "hint": "Prepares automated GST calculation and HSN invoice generation.",
                "default": True,
                "dependsOn": "gst_invoicing",
            },
            {
                "key": "acceptsReturns",
                "label": "Do you accept customer returns and exchanges?",
                "hint": "Configures 7/14 day return window policy and reverse logistics.",
                "default": True,
                "dependsOn": "returns_refunds",
            },
            {
                "key": "importsCatalog",
                "label": "Do you have an existing catalog (Shopify, Excel, CSV) to import?",
                "hint": "Enables one-click CSV/Excel product import onboarding review.",
                "default": False,
                # No dependsOn — always visible regardless of feature selection
            },
        ],
        "defaults": {
            "country": "India",
            "currency": "INR",
            "language": "English",
        },
        "status": "active",
    },
    {
        "vertical_key": "hotel",
        "label": "Hotel & Hospitality",
        "tagline": "Room-led hospitality with availability, rates, bookings and guest operations.",
        "industry": "Hospitality & Tourism",
        "business_types": [
            "Boutique Hotel & Resort",
            "Vacation Rental & Homestay",
            "Hostel & Co-living",
            "Serviced Apartments",
            "Banquets & Event Venues",
        ],
        "features": [
            {
                "key": "rooms_inventory",
                "category": "Rooms & Rates",
                "label": "Room Categories & Rate Plans",
                "description": "Manage room types, occupancy rules, seasonal pricing, and inclusions.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "direct_booking",
                "category": "Booking Engine",
                "label": "Direct Booking Engine",
                "description": "Commission-free guest booking with calendar date picker and instant confirmation.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "online_deposits",
                "category": "Booking Engine",
                "label": "Advance Deposits & Payments",
                "description": "Collect advance booking deposits, card holds, and generate folio invoices.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "guest_management",
                "category": "Guest Experience",
                "label": "Guest Folio & Check-In",
                "description": "Digital check-in, guest ID capture, and guest preferences records.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "housekeeping_ops",
                "category": "Operations",
                "label": "Housekeeping & Maintenance",
                "description": "Room cleaning status (Clean/Dirty/Inspected) and maintenance logs.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "reviews_guest",
                "category": "Guest Experience",
                "label": "Guest Reviews & Reputation",
                "description": "Post-stay review requests and verified guest testimonials.",
                "recommended": True,
                "defaultEnabled": True,
            },
        ],
        "questions": [
            {
                "key": "instantBooking",
                "label": "Will guests confirm bookings online instantly?",
                "hint": "Enables live calendar availability and instant payment checkout.",
                "default": True,
            },
            {
                "key": "multipleProperties",
                "label": "Do you operate more than one property / branch?",
                "hint": "Adds multi-property switching and property-scoped access control.",
                "default": False,
            },
            {
                "key": "foodBeverage",
                "label": "Do you offer dining / room service?",
                "hint": "Enables restaurant / dining menu folio billing.",
                "default": True,
            },
            {
                "key": "importsReservations",
                "label": "Do you have existing OTA reservations to import?",
                "hint": "Prepares booking import review before activation.",
                "default": False,
            },
        ],
        "defaults": {
            "country": "India",
            "currency": "INR",
            "language": "English",
        },
        "status": "active",
    },
    {
        "vertical_key": "service",
        "label": "Appointments & Services",
        "tagline": "Service-led business with calendar scheduling, team slots and client bookings.",
        "industry": "Professional & Personal Services",
        "business_types": [
            "Medical & Dental Clinic",
            "Salon, Spa & Wellness",
            "Legal & Financial Consulting",
            "Coaching & Tuition",
            "Freelance Agency & Studio",
        ],
        "features": [
            {
                "key": "service_catalog",
                "category": "Services & Menu",
                "label": "Service Menu & Pricing",
                "description": "Service duration, staff assignment, and transparent price list.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "calendar_scheduling",
                "category": "Appointments",
                "label": "Real-time Slot Booking",
                "description": "Time-slot picker synced with staff availability calendar.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "appointment_reminders",
                "category": "Appointments",
                "label": "WhatsApp / SMS Reminders",
                "description": "Automated appointment reminders to reduce no-shows.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "client_crm",
                "category": "Client Records",
                "label": "Client History & Notes",
                "description": "Track client visit records, consultation notes, and intake forms.",
                "recommended": True,
                "defaultEnabled": True,
            },
        ],
        "questions": [
            {
                "key": "staffScheduling",
                "label": "Do clients book specific staff members / specialists?",
                "hint": "Enables staff-wise calendar slots and commissions.",
                "default": True,
            },
            {
                "key": "onlineDeposit",
                "label": "Do you require an upfront booking fee or full payment?",
                "hint": "Connects payment gateway for booking deposit confirmation.",
                "default": True,
            },
        ],
        "defaults": {
            "country": "India",
            "currency": "INR",
            "language": "English",
        },
        "status": "active",
    },
    {
        "vertical_key": "restaurant",
        "label": "Restaurant & Dining",
        "tagline": "Food-led hospitality with digital menus, table reservation and delivery.",
        "industry": "Food & Beverage",
        "business_types": [
            "Fine Dining & Bistro",
            "Cafe & Bakery",
            "Fast Food & Cloud Kitchen",
            "Bar & Lounge",
            "Catering & Banquets",
        ],
        "features": [
            {
                "key": "digital_menu",
                "category": "Menu & Ordering",
                "label": "Digital QR & Web Menu",
                "description": "Categories, dietary tags (Veg/Non-Veg/Jain), modifiers and add-ons.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "table_reservation",
                "category": "Dining",
                "label": "Table Booking & Guest Count",
                "description": "Guest reservation with date, time slot, and guest party size.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "online_takeaway",
                "category": "Menu & Ordering",
                "label": "Online Pickup & Delivery",
                "description": "Direct ordering without high aggregator commissions.",
                "recommended": True,
                "defaultEnabled": True,
            },
        ],
        "questions": [
            {
                "key": "acceptsTakeaway",
                "label": "Do you offer takeaway or direct home delivery?",
                "hint": "Enables online food cart and delivery address capture.",
                "default": True,
            },
            {
                "key": "tableBooking",
                "label": "Do you accept table reservations online?",
                "hint": "Prepares table capacity and reservation slots.",
                "default": True,
            },
        ],
        "defaults": {
            "country": "India",
            "currency": "INR",
            "language": "English",
        },
        "status": "active",
    },
    {
        "vertical_key": "travel",
        "label": "Tour & Travel Packages",
        "tagline": "Itinerary-led travel with packages, departures, enquiries and booking.",
        "industry": "Travel & Tourism",
        "business_types": [
            "Holiday Packages & Tours",
            "Adventure & Trekking",
            "Custom Itinerary Travel",
        ],
        "features": [
            {
                "key": "tour_packages",
                "category": "Itineraries",
                "label": "Tour Packages & Day-wise Plan",
                "description": "Detailed day-wise itinerary, inclusions, exclusions, and hotel tiers.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "departure_dates",
                "category": "Booking",
                "label": "Fixed Departures & Pricing",
                "description": "Seasonal dates, seat availability, and per-person rates.",
                "recommended": True,
                "defaultEnabled": True,
            },
            {
                "key": "lead_inquiry",
                "category": "Inquiries",
                "label": "Custom Quote Lead Capture",
                "description": "Capture customized travel requirements and passenger details.",
                "recommended": True,
                "defaultEnabled": True,
            },
        ],
        "questions": [
            {
                "key": "fixedDepartures",
                "label": "Do you sell fixed group departure tours?",
                "hint": "Enables date calendar with remaining seat counts.",
                "default": True,
            },
            {
                "key": "customQuotes",
                "label": "Do you prepare custom itineraries upon inquiry?",
                "hint": "Enables customized quote form and CRM pipeline.",
                "default": True,
            },
        ],
        "defaults": {
            "country": "India",
            "currency": "INR",
            "language": "English",
        },
        "status": "active",
    },
    {
        "vertical_key": "rental",
        "label": "Rental",
        "tagline": "Returnable-asset rental with fleet, availability, pricing, booking, handover and return.",
        "industry": "Rental & Mobility",
        "business_types": [
            "Car Rental Services",
            "Bike Rental Services",
            "Equipment Rental Services",
        ],
        "features": [
            {
                "key": "rentalFleet",
                "category": "Fleet",
                "label": "Rental Fleet",
                "description": "Manage rentable assets, categories, specifications and operational status.",
                "recommended": True,
                "defaultEnabled": True,
                "required": True,
            },
            {
                "key": "rentalAvailability",
                "category": "Availability & Pricing",
                "label": "Availability & Rates",
                "description": "Date-time availability, rate plans, deposits and included usage.",
                "recommended": True,
                "defaultEnabled": True,
                "required": True,
            },
            {
                "key": "rentalBookings",
                "category": "Bookings",
                "label": "Rental Bookings",
                "description": "Quote, hold, confirm, extend and cancel governed rental bookings.",
                "recommended": True,
                "defaultEnabled": True,
                "required": True,
            },
            {
                "key": "rentalOperations",
                "category": "Operations",
                "label": "Handover & Returns",
                "description": "Pickup, inspection, return, deposit and assessed-charge lifecycle.",
                "recommended": True,
                "defaultEnabled": True,
                "required": True,
            },
        ],
        "questions": [
            {
                "key": "assetProfile",
                "label": "Which rental asset profile will you operate first?",
                "hint": "Car Rental is the first supported profile; Rental remains the vertical.",
                "default": "car",
            },
            {
                "key": "distancePricing",
                "label": "Do rates include a distance allowance?",
                "hint": "Adds included distance and deterministic overage rates to quotes.",
                "default": True,
            },
        ],
        "defaults": {
            "country": "India",
            "currency": "INR",
            "language": "English",
        },
        "status": "active",
    },
]


def migrate_platform_vertical_configs(settings: Settings) -> None:
    """Create platform_vertical_configs table and seed default vertical profiles."""
    engine = get_engine(settings.database_url)
    PlatformVerticalConfigModel.__table__.create(bind=engine, checkfirst=True)

    with Session(engine) as db:
        for seed in INITIAL_VERTICAL_SEEDS:
            existing = db.scalar(
                select(PlatformVerticalConfigModel).where(
                    PlatformVerticalConfigModel.vertical_key == seed["vertical_key"]
                )
            )
            if existing is None:
                config = PlatformVerticalConfigModel(
                    vertical_key=seed["vertical_key"],
                    label=seed["label"],
                    tagline=seed["tagline"],
                    industry=seed["industry"],
                    business_types=seed["business_types"],
                    features=seed["features"],
                    questions=seed["questions"],
                    defaults=seed["defaults"],
                    status=seed["status"],
                )
                db.add(config)
            else:
                from sqlalchemy import update
                db.execute(
                    update(PlatformVerticalConfigModel)
                    .where(PlatformVerticalConfigModel.vertical_key == seed["vertical_key"])
                    .values(
                        features=seed["features"],
                        questions=seed["questions"],
                        business_types=seed["business_types"],
                        defaults=seed["defaults"],
                        label=seed["label"],
                        tagline=seed["tagline"],
                        industry=seed["industry"],
                        status=seed["status"],
                    )
                )
        legacy_cms = db.scalar(
            select(PlatformVerticalConfigModel).where(
                PlatformVerticalConfigModel.vertical_key == "cms"
            )
        )
        if legacy_cms is not None:
            legacy_cms.status = "retired"
        db.commit()
    logger.info("platform_vertical_configs migration and seeding complete.")


if __name__ == "__main__":
    from app.core.config import get_settings
    migrate_platform_vertical_configs(get_settings())
    print("Migration executed successfully!")
