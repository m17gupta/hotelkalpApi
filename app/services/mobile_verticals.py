from __future__ import annotations

from typing import Any, Iterable


VERTICAL_MOBILE_CATALOG: dict[str, dict[str, Any]] = {
    "portfolio": {"label": "Portfolio", "status": "ready", "modules": []},
    "commerce": {"label": "Ecommerce", "status": "ready", "modules": [
        ("catalog", "Products & catalog", "Products, categories, attributes and pricing"),
        ("orders", "Orders & customers", "Orders, customers, checkout and fulfilment"),
        ("inventory", "Inventory", "Stock levels and availability"),
        ("finance", "Commerce finance", "Invoices and commercial reporting"),
    ]},
    "hotel": {"label": "Hotel", "status": "ready", "modules": [
        ("properties", "Properties & rooms", "Properties, rooms, types and availability"),
        ("reservations", "Bookings & guests", "Reservations, stays and guest records"),
        ("operations", "Hotel operations", "Housekeeping, services and maintenance"),
        ("finance", "Hotel finance", "Folios, invoices and payments"),
    ]},
    "travel": {"label": "Travel", "status": "ready", "modules": [
        ("packages", "Packages & departures", "Packages, itineraries and departure planning"),
        ("bookings", "Travel bookings", "Leads, travellers, bookings and operations"),
        ("finance", "Travel finance", "Invoices, supplier costs and reconciliation"),
    ]},
    "clinic": {"label": "Hospital / Clinic", "status": "ready", "modules": [
        ("appointments", "Appointments & OPD Queue", "Doctor slots, visit tokens and consultation queue"),
        ("patients", "Patient History & EMR", "UHID directory, vitals, allergies and encounter timeline"),
        ("tests", "Diagnostic Tests & Lab", "Test catalog, sample orders and clinical results"),
        ("medicines", "Medicines & Pharmacy", "Stock inventory, batch expiry and e-prescription dispensing"),
        ("management", "Clinic Management", "Doctors, departments, wards/beds and facility settings"),
    ]},
    "single_doctor": {"label": "Doctor Practice", "status": "coming_soon", "modules": [
        ("appointments", "Appointments", "Availability and appointment requests"),
        ("patients", "Patients", "Practice contacts and governed records"),
    ]},
    "real_estate": {"label": "Real Estate", "status": "ready", "modules": [
        ("companies", "Developers & companies", "Developer profiles and contact information"),
        ("properties", "Properties & listings", "Projects, listings, pricing and availability"),
        ("crm", "Enquiries & leads", "Qualification pipeline and agent follow-up"),
        ("visits", "Site visits", "Property visit scheduling and outcomes"),
        ("analytics", "Real Estate overview", "Listings, active leads and operational totals"),
    ]},
    "rental": {"label": "Rental", "status": "ready", "modules": [
        ("fleet", "Fleet", "Vehicles, categories, specifications and operating state"),
        ("availability", "Availability & rates", "Time-based availability, rate plans and policies"),
        ("bookings", "Quotes & bookings", "Deterministic quotes and rental booking lifecycle"),
        ("operations", "Handover & returns", "Licence checks, odometer, fuel and condition evidence"),
        ("finance", "Rental finance", "Deposits, assessed charges, invoices and refunds"),
        ("analytics", "Rental overview", "Fleet and booking operational summaries"),
    ]},
    "school": {"label": "School Management", "status": "coming_soon", "modules": [
        ("admissions", "Admissions", "Applicants, students and guardians"),
        ("academics", "Classes & attendance", "Classes, subjects, staff and attendance"),
        ("communication", "School communication", "Notices, forms and parent enquiries"),
    ]},
    "lms": {"label": "Course Management / LMS", "status": "coming_soon", "modules": [
        ("courses", "Courses & cohorts", "Courses, lessons, cohorts and instructors"),
        ("learning", "Learning delivery", "Enrolments, progress and assessments"),
        ("certification", "Certification", "Completion and certificate workflows"),
    ]},
    "construction": {"label": "Construction", "status": "coming_soon", "modules": [
        ("projects", "Projects & sites", "Projects, sites, milestones and contractors"),
        ("inspections", "Inspections & issues", "Site inspections and issue tracking"),
        ("documents", "Project documents", "Plans, updates and stakeholder documents"),
    ]},
    "event": {"label": "Event Management", "status": "coming_soon", "modules": [
        ("events", "Events & venues", "Events, venues, sessions and schedules"),
        ("registrations", "Registrations", "Attendees, registration and communication"),
        ("vendors", "Vendors", "Vendor coordination and event operations"),
    ]},
}


def _packs(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.lower().replace("business portfolio", "business_portfolio").replace("real estate", "real_estate")
    raw: Iterable[Any] = value if isinstance(value, (list, tuple, set)) else str(value or "").replace(",", " ").split()
    aliases = {"business portfolio": "portfolio", "business_portfolio": "portfolio", "cms": "portfolio", "website": "portfolio", "general": "portfolio", "ecommerce": "commerce", "hospitality": "hotel", "real estate": "real_estate", "real-estate": "real_estate", "property": "real_estate", "vehicle-rental": "rental", "car-rental": "rental", "learning": "lms", "events": "event"}
    return list(dict.fromkeys(aliases.get(str(item).strip().lower(), str(item).strip().lower()) for item in raw if str(item).strip()))


def mobile_vertical_profile(vertical_packs: Any, permissions: Iterable[str] = ()) -> dict[str, Any]:
    packs = _packs(vertical_packs)
    known = [pack for pack in packs if pack in VERTICAL_MOBILE_CATALOG]
    primary = known[0] if known else "portfolio"
    if primary == "portfolio" and "real_estate" in known:
        primary = "real_estate"
    definition = VERTICAL_MOBILE_CATALOG.get(primary, VERTICAL_MOBILE_CATALOG["portfolio"])
    grants = set(permissions)
    shared = []
    shared.extend([
        {"key": "cms", "label": "Website & CMS", "description": "Pages, content, forms, SEO and publishing", "status": "available" if any(p.startswith(("publishing.", "forms.")) for p in grants) else "restricted"},
        {"key": "growth", "label": "Growth Studio", "description": "Campaign planning and brand publishing tools", "status": "available" if any(p.startswith(("growth.", "publishing.")) for p in grants) else "restricted"},
    ])
    modules = [
        {"key": key, "label": label, "description": description, "status": "available" if definition["status"] == "ready" else "coming_soon"}
        for key, label, description in definition["modules"]
        if key not in {item["key"] for item in shared}
    ]
    return {
        "primary": primary,
        "packs": packs,
        "label": definition["label"],
        "status": definition["status"],
        "modules": [*shared, *modules],
        "settings": ["business-profile", "team-access", "appearance", "notifications"],
    }
