"""Directory classification only. Keys are stable URL components, never grants or tenant IDs."""

import re
from typing import Any

# First value is the display label. Subsequent values are exact historical type aliases.
BUSINESS_CATEGORIES = {
    "solar-services": [
        "Solar Services",
        "solar installation services",
        "solar",
        "solar energy services"
    ],
    "real-estate": [
        "Real Estate",
        "synthetic real estate demonstration",
        "real estate services",
        "property"
    ],
    "appointment-service-booking": [
        "Appointment & Service Booking",
        "freelance & agency services",
        "appointment services",
        "service booking"
    ],
    "loan-services": [
        "Loan Services",
        "loan service"
    ],
    "community": [
        "Community",
        "social support services",
        "community development services",
        "social support"
    ],
    "environmental-services": [
        "Environmental Services",
        "carbon offset solutions & environmental consulting"
    ],
    "business-consulting": [
        "Business Consulting",
        "business transformation services"
    ],
    "creative-agency": [
        "Creative Agency",
        "agency portfolio"
    ],
    "website": [
        "Business Website",
        "simple website cms"
    ],
    "doctor-practice": [
        "Doctor Practice",
        "single doctor",
        "doctor"
    ],
    "clinic": [
        "Clinic",
        "hospital / clinic"
    ],
    "salon": [
        "Salon",
        "beauty salon",
        "hair salon"
    ],
    "barber-shop": [
        "Barber Shop",
        "barber",
        "barbershop"
    ],
    "spa": [
        "Spa"
    ],
    "wedding-garden": [
        "Wedding Garden"
    ],
    "event-management": [
        "Event Management",
        "event",
        "events"
    ],
    "banquet-hall": [
        "Banquet Hall"
    ],
    "jewellery": [
        "Jewellery",
        "jewelry"
    ],
    "clothing": [
        "Clothing",
        "fashion & apparel sales",
        "apparel"
    ],
    "footwear": [
        "Footwear & Accessories",
        "footwear"
    ],
    "marble": [
        "Marble",
        "marble supply & distribution"
    ],
    "food-grocery": [
        "Food & Grocery",
        "food grocery"
    ],
    "retail-store": [
        "Retail Store",
        "product & retail selling"
    ],
    "electronics": [
        "Electronics",
        "electronics & gadget store"
    ],
    "furniture": [
        "Furniture",
        "furniture sales"
    ],
    "luxury-hotel": [
        "Luxury Hotel"
    ],
    "guest-house": [
        "Guest House"
    ],
    "resort": [
        "Resort"
    ],
    "boutique": [
        "Boutique"
    ],
    "homestay": [
        "Homestay"
    ],
    "travel-agency": [
        "Travel Agency"
    ],
    "tour-operator": [
        "Tour Operator"
    ],
    "car-rental": [
        "Car Rental"
    ],
    "bike-rental": [
        "Bike Rental"
    ]
}


def _key(value: str) -> str:
    words = re.sub(r"[-_\s]+", " ", value.casefold()).strip()
    return re.sub(r"\s*&\s*", " and ", words)


_BY_TYPE = {
    _key(value): {"slug": slug, "label": names[0]}
    for slug, names in BUSINESS_CATEGORIES.items()
    for value in (slug, *names)
}


def category_for(raw: object) -> dict[str, str] | None:
    if isinstance(raw, str):
        category = _BY_TYPE.get(_key(raw))
        if category:
            return dict(category)
    return None


def directory_payload(tenants: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Enrich only authorized rows after scope checks, without mutating cached source rows."""
    rows = []
    for tenant in tenants:
        payload = tenant.get("payload")
        raw = tenant.get("business_type") or (payload.get("business_type") if isinstance(payload, dict) else None)
        rows.append({**tenant, "business_category": category_for(raw)})
    return {"tenants": rows}
