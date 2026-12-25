from __future__ import annotations

import re
import json
from datetime import UTC, datetime
from typing import Any
from bson import ObjectId

from app.schemas.studio import StudioSection
from app.services.site_templates import normalize_site_vertical
from app.core.openai_client import get_openai_client


WORKSPACE_SEED_VERSION = "1.0.0"


def _now() -> datetime:
    return datetime.now(UTC)


def _slug(value: object, fallback: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return normalized[:120] or fallback


def _deep_get(value: object, *paths: tuple[str, ...], fallback: object = None) -> object:
    for path in paths:
        current = value
        for key in path:
            if not isinstance(current, dict):
                current = None
                break
            current = current.get(key)
        if current not in (None, "", [], {}):
            return current
    return fallback


def _count(collection, query: dict[str, Any] | None = None) -> int:
    counter = getattr(collection, "count_documents", None)
    if callable(counter):
        return int(counter(query or {}))
    return len(list(collection.find(query or {})))


def _section(section_id: str, section_type: str, *, heading: str = "", body: str = "", variant: str = "default", data_source: dict[str, Any] | None = None, content: dict[str, Any] | None = None) -> dict[str, Any]:
    merged_content = dict(content or {})
    if heading:
        merged_content.setdefault("heading", heading)
    if body:
        merged_content.setdefault("body", body)
    return StudioSection.model_validate({
        "id": section_id,
        "type": section_type,
        "version": "1.0.0",
        "enabled": True,
        "variant": variant,
        "props": {},
        "content": merged_content,
        "dataSource": data_source or {"kind": "static" if merged_content else "none"},
        "visibility": {},
        "style": {"container": "content", "spacing": "comfortable"},
        "analytics": {"trackVisibility": True},
        "provenance": {"origin": "onboarding_workspace", "seedVersion": WORKSPACE_SEED_VERSION},
    }).model_dump(mode="json")


def _page(page_key: str, route: str, title: str, description: str, page_type: str, sections: list[dict[str, Any]], *, tenant_slug: str, template_family: str, now: datetime) -> dict[str, Any]:
    payload = {
        "slug": page_key,
        "route": route,
        "route_path": route,
        "title": {"en": title},
        "status": "draft",
        "schemaVersion": "2.0.0",
        "templateFamily": template_family,
        "templateVersion": "2.0.0" if template_family == "kalp-ecommerce" else "1.0.0",
        "studioRevision": 1,
        "content": sections,
        "blocks": sections,
        "metaTitle": {"en": title},
        "metaDescription": {"en": description},
        "seo_title": title,
        "seo_description": description,
        "type": page_type,
        "isHomepage": page_key == "home",
        "isPublished": False,
        "fallbackPolicy": "database_first",
        "provenance": {"origin": "onboarding_workspace", "seedVersion": WORKSPACE_SEED_VERSION},
        "createdAt": now,
        "updatedAt": now,
    }
    return {"tenant_slug": tenant_slug, "document_key": page_key, "payload": payload, **payload}


def _logical_pages(*, tenant_slug: str, business_name: str, industry: str, tagline: str, vertical: str, now: datetime) -> list[dict[str, Any]]:
    commerce = vertical == "ecommerce"
    family = "kalp-ecommerce" if commerce else "kalp-cms"
    home_sections = [
        _section("home-announcement", "announcement.bar", content={"text": "Welcome to our new website"}, variant="slim"),
        _section("home-hero", "hero.split", heading=tagline, body=f"Discover {business_name}, built around {industry.lower()} with clear information and useful customer journeys.", variant="editorial"),
        _section("home-trust", "trust.strip", heading="Why customers choose us", content={"items": ["Clear information", "Responsive support", "Reliable delivery"]}),
    ]
    if commerce:
        home_sections.append(_section("home-featured-products", "product.grid", heading="Featured products", variant="cards", data_source={"kind": "catalog", "limit": 8}))
    home_sections.extend([
        _section("home-story", "story.feature", heading=f"The {business_name} story", body=f"Share the people, standards and purpose behind this {industry.lower()} business.", variant="split"),
        _section("home-newsletter", "newsletter.form", heading="Stay connected", body="Receive product, service and business updates.", data_source={"kind": "form", "reference": "newsletter"}),
    ])
    pages = [
        _page("home", "/", f"{business_name} — {tagline}", f"Official website of {business_name}.", "home-page", home_sections, tenant_slug=tenant_slug, template_family=family, now=now),
        _page("about", "/about", f"About {business_name}", f"Learn about {business_name}, its purpose and standards.", "content-page", [
            _section("about-hero", "hero.split", heading=f"About {business_name}", body=f"A {industry.lower()} business designed around trust, clarity and customer value."),
            _section("about-story", "story.feature", heading="Our story", body="Replace this governed draft with the approved business history, team and operating principles."),
        ], tenant_slug=tenant_slug, template_family=family, now=now),
        _page("contact", "/contact", f"Contact {business_name}", f"Contact and support information for {business_name}.", "contact-page", [
            _section("contact-hero", "hero.split", heading="How can we help?", body="Use the contact details or form below and the team will respond."),
            _section("contact-form", "rich-text", heading="Contact details", body="Add the approved email, telephone, address and business hours here.", data_source={"kind": "form", "reference": "contact"}),
        ], tenant_slug=tenant_slug, template_family=family, now=now),
    ]
    if commerce:
        pages.insert(1, _page("shop", "/shop", f"Shop {business_name}", f"Browse the {business_name} catalog.", "catalog-page", [
            _section("shop-hero", "hero.split", heading="Explore the collection", body="Products, categories, prices and availability are loaded from the business catalog."),
            _section("shop-products", "product.grid", heading="All products", variant="catalog", data_source={"kind": "catalog", "limit": 24}),
        ], tenant_slug=tenant_slug, template_family=family, now=now))
        pages.insert(2, _page("product", "/products/:slug", "Product details", "Dynamic product information, variants and availability.", "product-template", [
            _section("product-details", "product.detail", heading="Product details", body="This template binds to the selected product at runtime.", data_source={"kind": "catalog", "limit": 1}),
        ], tenant_slug=tenant_slug, template_family=family, now=now))
    policies = [
        ("privacy-policy", "/privacy-policy", "Privacy policy", "Explain what customer data is collected, why it is used, retention and customer rights."),
        ("terms", "/terms", "Terms and conditions", "Define the approved terms governing use of this website and its services."),
        ("cookie-policy", "/cookie-policy", "Cookie policy", "Document essential, analytics and marketing cookies plus customer controls."),
    ]
    if commerce:
        policies.extend([
            ("shipping-policy", "/shipping-policy", "Shipping policy", "Document shipping regions, charges, tracking and delivery windows."),
            ("returns-refunds", "/returns-refunds", "Returns and refunds", "Document eligibility, return windows, condition requirements and refund timing."),
        ])
    for key, route, title, body in policies:
        pages.append(_page(key, route, f"{title} | {business_name}", body, "policy-page", [
            _section(f"{key}-content", "policy.content", heading=title, body=body, variant="legal"),
        ], tenant_slug=tenant_slug, template_family=family, now=now))
    return pages


def fetch_seed_data_from_openai(business_type: str) -> dict | None:
    client = get_openai_client()
    if client is None:
        return None
        
    prompt = f"""
    Generate professional seed data for a business of type: "{business_type}".
    You must generate:
    1. A relevant attribute set (with 3 attributes matching the industry, e.g. for clothing: size, fabric, color).
    2. Exactly 3 categories relevant to this business type.
    3. Exactly 5 products distributed across these 3 categories, each with relevant attribute values.
    
    Ensure all product SKUs are clean uppercase identifiers (e.g. PROD-SKU-1).
    """
    
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["attribute_set", "categories", "products"],
        "properties": {
            "attribute_set": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "description", "attributes"],
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "attributes": {
                        "type": "array",
                        "minItems": 3,
                        "maxItems": 5,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["key", "label", "dataType", "filterable"],
                            "properties": {
                                "key": {"type": "string"},
                                "label": {"type": "string"},
                                "dataType": {"type": "string"},
                                "filterable": {"type": "boolean"}
                            }
                        }
                    }
                }
            },
            "categories": {
                "type": "array",
                "minItems": 3,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["name", "description"],
                    "properties": {
                        "name": {"type": "string"},
                        "description": {"type": "string"}
                    }
                }
            },
            "products": {
                "type": "array",
                "minItems": 5,
                "maxItems": 5,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["name", "sku", "description", "price", "category_index", "attrs"],
                    "properties": {
                        "name": {"type": "string"},
                        "sku": {"type": "string"},
                        "description": {"type": "string"},
                        "price": {"type": "number"},
                        "category_index": {"type": "integer"},
                        "attrs": {
                            "type": "array",
                            "description": "List of attribute key-value pairs. Keys must exactly match the keys of the attributes in the attribute_set",
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["key", "value"],
                                "properties": {
                                    "key": {"type": "string"},
                                    "value": {"type": "string"}
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "You are a database seeding generator helper. You strictly output JSON data matching the requested schema."},
                {"role": "user", "content": prompt}
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "seeding_structure",
                    "strict": True,
                    "schema": schema
                }
            },
            temperature=0.2
        )
        data_str = response.choices[0].message.content
        data = json.loads(data_str)
        if data and "products" in data:
            for prod in data["products"]:
                if isinstance(prod.get("attrs"), list):
                    prod["attrs"] = {
                        item["key"]: item["value"]
                        for item in prod["attrs"]
                        if isinstance(item, dict) and "key" in item and "value" in item
                    }
        return data
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning(f"Failed to fetch seed data from OpenAI: {exc}")
        return None


def seed_business_type_data(database, business_type: str, tenant_slug: str, tenant_id: str):
    # Try fetching dynamic seeds from OpenAI first
    seeded_data = fetch_seed_data_from_openai(business_type)
    
    now = datetime.now()
    
    if seeded_data:
        # Extract schema data directly from GPT response
        attr_set_name = seeded_data["attribute_set"]["name"]
        attributes = seeded_data["attribute_set"]["attributes"]
        categories_data = seeded_data["categories"]
        products_data = seeded_data["products"]
    else:
        # Fallback to static seeds if OpenAI is unavailable or errors
        bt_lower = (business_type or "").lower()
        if "furniture" in bt_lower:
            attr_set_name = "Furniture Attribute Set"
            attributes = [
                {"key": "material", "label": "Material", "dataType": "text", "filterable": True},
                {"key": "dimensions", "label": "Dimensions", "dataType": "text", "filterable": False},
                {"key": "finish", "label": "Finish", "dataType": "text", "filterable": True}
            ]
            categories_data = [
                {"name": "Living Room", "description": "Sofas, coffee tables, and living room furniture"},
                {"name": "Bedroom", "description": "Beds, wardrobes, and nightstands"},
                {"name": "Office", "description": "Desks, office chairs, and bookshelves"}
            ]
            products_data = [
                {
                    "name": "Solid Oak Dining Table",
                    "sku": "FURN-OAK-TAB",
                    "description": "Crafted from 100% solid oak, seats up to 6 people comfortably.",
                    "price": 45000.0,
                    "category_index": 0,
                    "attrs": {"material": "Solid Oak", "dimensions": "180x90x75 cm", "finish": "Natural Oak"}
                },
                {
                    "name": "Ergonomic Office Chair",
                    "sku": "FURN-ERG-CHR",
                    "description": "Fully adjustable mesh office chair with lumbar support and armrests.",
                    "price": 12500.0,
                    "category_index": 2,
                    "attrs": {"material": "Mesh & Steel", "dimensions": "65x65x120 cm", "finish": "Matte Black"}
                },
                {
                    "name": "Minimalist Sofa Bed",
                    "sku": "FURN-MIN-SOF",
                    "description": "Sleek 3-seater sofa that converts into a comfortable double bed.",
                    "price": 32000.0,
                    "category_index": 0,
                    "attrs": {"material": "Fabric & Pine Wood", "dimensions": "200x85x80 cm", "finish": "Grey Fabric"}
                },
                {
                    "name": "Teak Wood Wardrobe",
                    "sku": "FURN-TEK-WRD",
                    "description": "Double door spacious wardrobe made of seasoned teak wood.",
                    "price": 55000.0,
                    "category_index": 1,
                    "attrs": {"material": "Teak Wood", "dimensions": "120x60x200 cm", "finish": "Teak Finish"}
                },
                {
                    "name": "Modern Study Desk",
                    "sku": "FURN-MOD-DSK",
                    "description": "Compact desk with 2 drawers, perfect for home office setup.",
                    "price": 8900.0,
                    "category_index": 2,
                    "attrs": {"material": "MDF & Metal", "dimensions": "110x55x75 cm", "finish": "White & Wood"}
                }
            ]
        elif "apparel" in bt_lower or "clothing" in bt_lower or "fashion" in bt_lower:
            attr_set_name = "Clothing Attribute Set"
            attributes = [
                {"key": "size", "label": "Size", "dataType": "text", "filterable": True},
                {"key": "fabric", "label": "Fabric", "dataType": "text", "filterable": True},
                {"key": "color", "label": "Color", "dataType": "text", "filterable": True}
            ]
            categories_data = [
                {"name": "Men", "description": "Apparel, footwear and accessories for men"},
                {"name": "Women", "description": "Apparel, footwear and accessories for women"},
                {"name": "Accessories", "description": "Bags, scarves, and jewelry"}
            ]
            products_data = [
                {
                    "name": "Classic Cotton T-Shirt",
                    "sku": "AP-M-TSHIRT",
                    "description": "100% organic cotton crewneck t-shirt, pre-shrunk.",
                    "price": 999.0,
                    "category_index": 0,
                    "attrs": {"size": "L", "fabric": "Organic Cotton", "color": "Navy Blue"}
                },
                {
                    "name": "Summer Floral Dress",
                    "sku": "AP-W-DRESS",
                    "description": "Lightweight, breathable A-line dress with all-over floral print.",
                    "price": 2499.0,
                    "category_index": 1,
                    "attrs": {"size": "M", "fabric": "Rayon", "color": "Yellow Floral"}
                },
                {
                    "name": "Leather Weekend Bag",
                    "sku": "AP-A-BAG",
                    "description": "Genuine full-grain leather duffel bag, perfect for weekend getaways.",
                    "price": 4999.0,
                    "category_index": 2,
                    "attrs": {"size": "Standard", "fabric": "Full-grain Leather", "color": "Tan Brown"}
                },
                {
                    "name": "Slim Fit Denim Jeans",
                    "sku": "AP-M-JEANS",
                    "description": "Classic 5-pocket stretch denim jeans with slim fit silhouette.",
                    "price": 1999.0,
                    "category_index": 0,
                    "attrs": {"size": "32", "fabric": "Cotton Denim", "color": "Dark Indigo"}
                },
                {
                    "name": "Wool Knit Scarf",
                    "sku": "AP-A-SCARF",
                    "description": "Soft merino wool knit scarf for warmth and comfort.",
                    "price": 1299.0,
                    "category_index": 2,
                    "attrs": {"size": "One Size", "fabric": "Merino Wool", "color": "Charcoal Grey"}
                }
            ]
        elif "beauty" in bt_lower or "skincare" in bt_lower:
            attr_set_name = "Beauty Attribute Set"
            attributes = [
                {"key": "skin_type", "label": "Skin Type", "dataType": "text", "filterable": True},
                {"key": "volume", "label": "Volume", "dataType": "text", "filterable": False},
                {"key": "ingredients", "label": "Key Ingredients", "dataType": "text", "filterable": True}
            ]
            categories_data = [
                {"name": "Face", "description": "Cleansers, serums, and facial moisturizers"},
                {"name": "Body", "description": "Body lotions, washes, and scrubs"},
                {"name": "Hair", "description": "Shampoos, conditioners, and hair treatments"}
            ]
            products_data = [
                {
                    "name": "Hydrating Facial Cleanser",
                    "sku": "BE-F-CLEAN",
                    "description": "Gentle non-foaming cleanser with hyaluronic acid and ceramides.",
                    "price": 799.0,
                    "category_index": 0,
                    "attrs": {"skin_type": "Dry to Normal", "volume": "236 ml", "ingredients": "Hyaluronic Acid, Ceramides"}
                },
                {
                    "name": "Nourishing Body Lotion",
                    "sku": "BE-B-LOTION",
                    "description": "Fast-absorbing body lotion with shea butter and vitamin E.",
                    "price": 599.0,
                    "category_index": 1,
                    "attrs": {"skin_type": "All Skin Types", "volume": "400 ml", "ingredients": "Shea Butter, Vitamin E"}
                },
                {
                    "name": "Argan Oil Hair Mask",
                    "sku": "BE-H-MASK",
                    "description": "Deep conditioning treatment mask to restore and hydrate dry hair.",
                    "price": 999.0,
                    "category_index": 2,
                    "attrs": {"skin_type": "Dry/Damaged Hair", "volume": "200 ml", "ingredients": "Argan Oil, Keratin"}
                },
                {
                    "name": "Vitamin C Serum",
                    "sku": "BE-F-SERUM",
                    "description": "Brightening serum with 10% pure vitamin C and ferulic acid.",
                    "price": 1299.0,
                    "category_index": 0,
                    "attrs": {"skin_type": "Dull or Aging Skin", "volume": "30 ml", "ingredients": "Vitamin C, Ferulic Acid"}
                },
                {
                    "name": "Gentle Exfoliating Scrub",
                    "sku": "BE-F-SCRUB",
                    "description": "Fine micro-bead scrub to remove dead skin cells and unclog pores.",
                    "price": 499.0,
                    "category_index": 0,
                    "attrs": {"skin_type": "Oily/Combination", "volume": "100 g", "ingredients": "Salicylic Acid, Aloe Vera"}
                }
            ]
        elif "pharmacy" in bt_lower or "medicine" in bt_lower or "medical" in bt_lower:
            attr_set_name = "Medical Attribute Set"
            attributes = [
                {"key": "dosage", "label": "Dosage", "dataType": "text", "filterable": False},
                {"key": "prescription_required", "label": "Prescription Required", "dataType": "text", "filterable": True},
                {"key": "expiry", "label": "Shelf Life", "dataType": "text", "filterable": False}
            ]
            categories_data = [
                {"name": "Over-the-Counter", "description": "Common cold, cough, and pain relievers"},
                {"name": "Supplements", "description": "Vitamins, minerals, and dietary supplements"},
                {"name": "First Aid", "description": "Bandages, antiseptics, and wound care"}
            ]
            products_data = [
                {
                    "name": "Allergy Relief Tablets",
                    "sku": "MED-OTC-ALLERGY",
                    "description": "24-hour non-drowsy relief from sneezing, runny nose, and itchy eyes.",
                    "price": 299.0,
                    "category_index": 0,
                    "attrs": {"dosage": "10 mg daily", "prescription_required": "No", "expiry": "24 Months"}
                },
                {
                    "name": "Multivitamin Gummies",
                    "sku": "MED-SUP-VITAMINS",
                    "description": "Essential daily vitamins A, C, D, E, B6, B12 for energy and immunity.",
                    "price": 699.0,
                    "category_index": 1,
                    "attrs": {"dosage": "2 gummies daily", "prescription_required": "No", "expiry": "18 Months"}
                },
                {
                    "name": "Adhesive Bandages Box",
                    "sku": "MED-AID-BANDAGE",
                    "description": "Flexible fabric sterile bandages in assorted sizes, box of 50.",
                    "price": 149.0,
                    "category_index": 2,
                    "attrs": {"dosage": "Apply to wound", "prescription_required": "No", "expiry": "60 Months"}
                },
                {
                    "name": "Pain Relief Gel",
                    "sku": "MED-OTC-PAINGEL",
                    "description": "Topical anti-inflammatory gel for muscle pain, sprains, and joint stiffness.",
                    "price": 249.0,
                    "category_index": 0,
                    "attrs": {"dosage": "Apply 3-4 times daily", "prescription_required": "No", "expiry": "24 Months"}
                },
                {
                    "name": "Antiseptic Liquid",
                    "sku": "MED-AID-ANTISEPTIC",
                    "description": "Diluted antiseptic solution for cleaning cuts, bites, and minor stings.",
                    "price": 199.0,
                    "category_index": 2,
                    "attrs": {"dosage": "Dilute before use", "prescription_required": "No", "expiry": "36 Months"}
                }
            ]
        elif "hotel" in bt_lower or "room" in bt_lower or "stay" in bt_lower or "hospitality" in bt_lower or "rental" in bt_lower or "homestay" in bt_lower:
            attr_set_name = "Hospitality Attribute Set"
            attributes = [
                {"key": "room_type", "label": "Room Type", "dataType": "text", "filterable": True},
                {"key": "amenities", "label": "Amenities", "dataType": "text", "filterable": True},
                {"key": "occupancy", "label": "Max Occupancy", "dataType": "text", "filterable": True}
            ]
            categories_data = [
                {"name": "Deluxe Suite", "description": "Spacious luxury suites with ocean or city views"},
                {"name": "Standard Room", "description": "Comfortable hotel rooms with basic amenities"},
                {"name": "Family Villa", "description": "Multi-room villas suitable for family vacations"}
            ]
            products_data = [
                {
                    "name": "Ocean View Deluxe Suite",
                    "sku": "HTL-DLX-OCEAN",
                    "description": "King bed suite with private balcony, mini-bar, and panoramic ocean view.",
                    "price": 8500.0,
                    "category_index": 0,
                    "attrs": {"room_type": "Suite", "amenities": "Wifi, AC, Balcony, Minibar", "occupancy": "2 Adults"}
                },
                {
                    "name": "Cozy Twin Bed Room",
                    "sku": "HTL-STD-TWIN",
                    "description": "Standard room with twin beds, work desk, and high-speed internet.",
                    "price": 3500.0,
                    "category_index": 1,
                    "attrs": {"room_type": "Twin Room", "amenities": "Wifi, AC, Work Desk", "occupancy": "2 Adults"}
                },
                {
                    "name": "Spacious Family Villa",
                    "sku": "HTL-VIL-FAMILY",
                    "description": "3-bedroom villa with private pool, kitchen, and living area.",
                    "price": 22000.0,
                    "category_index": 2,
                    "attrs": {"room_type": "Villa", "amenities": "Private Pool, Wifi, AC, Kitchen", "occupancy": "6 Adults"}
                },
                {
                    "name": "Executive City Suite",
                    "sku": "HTL-DLX-EXEC",
                    "description": "Executive suite with skyline views, king bed, and lounge access.",
                    "price": 9500.0,
                    "category_index": 0,
                    "attrs": {"room_type": "Suite", "amenities": "Wifi, AC, Lounge Access", "occupancy": "2 Adults"}
                },
                {
                    "name": "Single Economy Room",
                    "sku": "HTL-STD-SINGLE",
                    "description": "Compact room with a single bed, ideal for solo business travelers.",
                    "price": 2500.0,
                    "category_index": 1,
                    "attrs": {"room_type": "Single", "amenities": "Wifi, AC", "occupancy": "1 Adult"}
                }
            ]
        else:
            attr_set_name = "General Attribute Set"
            attributes = [
                {"key": "weight", "label": "Weight", "dataType": "text", "filterable": False},
                {"key": "color", "label": "Color", "dataType": "text", "filterable": True},
                {"key": "brand", "label": "Brand", "dataType": "text", "filterable": True}
            ]
            categories_data = [
                {"name": "Electronics", "description": "Gadgets, accessories, and smart devices"},
                {"name": "Home Decor", "description": "Vases, candles, wall art and decorations"},
                {"name": "Gift Items", "description": "Scented candle sets, gift cards and bundles"}
            ]
            products_data = [
                {
                    "name": "Portable Bluetooth Speaker",
                    "sku": "GEN-ELEC-SPEAKER",
                    "description": "Waterproof portable speaker with 12 hours of playtime and rich bass.",
                    "price": 2999.0,
                    "category_index": 0,
                    "attrs": {"weight": "450 g", "color": "Midnight Black", "brand": "SonicWave"}
                },
                {
                    "name": "Ceramic Flower Vase",
                    "sku": "GEN-DEC-VASE",
                    "description": "Handcrafted minimalist ceramic vase, elegant home decor accessory.",
                    "price": 1499.0,
                    "category_index": 1,
                    "attrs": {"weight": "1.2 kg", "color": "Off-White", "brand": "ClayArt"}
                },
                {
                    "name": "Scented Candle Gift Set",
                    "sku": "GEN-GFT-CANDLES",
                    "description": "Set of 3 natural soy wax scented candles: Lavender, Rose, and Vanilla.",
                    "price": 999.0,
                    "category_index": 2,
                    "attrs": {"weight": "600 g", "color": "Assorted", "brand": "AromaGlow"}
                },
                {
                    "name": "Wireless Charging Pad",
                    "sku": "GEN-ELEC-CHARGE",
                    "description": "15W fast wireless charging pad compatible with Qi-enabled smartphones.",
                    "price": 1299.0,
                    "category_index": 0,
                    "attrs": {"weight": "150 g", "color": "Space Grey", "brand": "VoltCharge"}
                },
                {
                    "name": "Abstract Wall Art Print",
                    "sku": "GEN-DEC-WALLART",
                    "description": "Framed canvas print of abstract geometric painting, size 40x50 cm.",
                    "price": 1899.0,
                    "category_index": 1,
                    "attrs": {"weight": "800 g", "color": "Multicolor", "brand": "CanvasDec"}
                }
            ]

    # Create Attribute Set
    attr_set_slug = attr_set_name.lower().replace(" ", "-")
    existing_attr_set = database["commerce_attribute_sets"].find_one({"slug": attr_set_slug})
    if existing_attr_set:
        attr_set_id = existing_attr_set["_id"]
    else:
        attr_set_id = ObjectId()
        database["commerce_attribute_sets"].insert_one({
            "_id": attr_set_id,
            "name": attr_set_name,
            "slug": attr_set_slug,
            "key": attr_set_slug,
            "description": f"Standard attributes for {business_type}",
            "appliesTo": "product",
            "attribute_ids": [],
            "attributes": attributes,
            "vertical_bindings": [tenant_slug],
            "status": "active",
            "createdAt": now,
            "updatedAt": now,
        })
    
    # Also register these attribute keys into commerce_attribute_definitions
    for attr in attributes:
        database["commerce_attribute_definitions"].update_one(
            {"key": attr["key"]},
            {
                "$setOnInsert": {
                    "key": attr["key"],
                    "label": attr["label"],
                    "dataType": attr["dataType"],
                    "filterable": attr["filterable"],
                    "source": "onboarding",
                    "createdAt": now,
                    "updatedAt": now
                }
            },
            upsert=True
        )

    # Create Categories
    category_ids = []
    for cat in categories_data:
        cat_slug = cat["name"].lower().replace(" ", "-")
        existing_cat = database["commerce_categories"].find_one({"slug": cat_slug})
        if existing_cat:
            category_ids.append(existing_cat["_id"])
        else:
            cat_id = ObjectId()
            database["commerce_categories"].insert_one({
                "_id": cat_id,
                "name": cat["name"],
                "slug": cat_slug,
                "type": "category",
                "description": cat["description"],
                "pageStatus": "published",
                "parentId": None,
                "bannerImageUrl": "",
                "metaTitle": cat["name"],
                "metaDescription": cat["description"],
                "templateKey": "category-sidebar",
                "productTemplateKey": "product-split",
                "attributeSetIds": [attr_set_id],
                "productTypeKeys": [],
                "createdAt": now,
                "updatedAt": now
            })
            category_ids.append(cat_id)

    # Create Products and Variants
    for prod in products_data:
        prod_slug = prod["name"].lower().replace(" ", "-")
        cat_id = category_ids[prod["category_index"]] if prod["category_index"] < len(category_ids) else category_ids[0]
        
        # Format attributeValues
        attr_values = []
        for k, v in prod["attrs"].items():
            attr_values.append({"key": k, "value": v})

        existing_prod = database["commerce_products"].find_one({"slug": prod_slug})
        if existing_prod:
            prod_id = existing_prod["_id"]
        else:
            prod_id = ObjectId()
            database["commerce_products"].insert_one({
                "_id": prod_id,
                "name": prod["name"],
                "slug": prod_slug,
                "sku": prod["sku"],
                "description": prod["description"],
                "status": "active",
                "type": "physical",
                "categoryIds": [cat_id],
                "attributeSetIds": [attr_set_id],
                "categorySlugs": [database["commerce_categories"].find_one({"_id": cat_id})["slug"]],
                "attributeSetSlugs": [attr_set_slug],
                "pricing": {
                    "price": prod["price"],
                    "compareAtPrice": 0.0,
                    "costPerItem": 0.0,
                    "chargeTax": True,
                    "trackQuantity": True,
                },
                "options": [],
                "productAttributes": attr_values,
                "gallery": [],
                "primaryImageId": None,
                "primaryCategoryId": cat_id,
                "relatedProductIds": [],
                "templateKey": "product-split",
                "formId": None,
                "price": prod["price"],
                "weight": 1.0,
                "createdAt": now,
                "updatedAt": now
            })

        # Create Variant
        existing_variant = database["commerce_variants"].find_one({"productId": prod_id})
        if not existing_variant:
            variant_id = ObjectId()
            database["commerce_variants"].insert_one({
                "_id": variant_id,
                "productId": prod_id,
                "sku": f"{prod['sku']}-VAR",
                "title": prod["name"],
                "price": prod["price"],
                "stock": 100,
                "compareAtPrice": 0.0,
                "weight": 1.0,
                "imageId": None,
                "status": "active",
                "currency": "INR",
                "optionValues": {},
                "attributeValues": attr_values,
                "createdAt": now,
                "updatedAt": now
            })


def initialize_website_workspace(database, *, tenant, extra_metadata: dict[str, Any], website_seed: dict[str, Any] | None = None) -> dict[str, Any]:
    """Create the editable website dataset once and preserve subsequent Studio edits."""
    now = _now()
    seed = website_seed or {}
    profile = extra_metadata.get("businessProfile") if isinstance(extra_metadata.get("businessProfile"), dict) else {}
    brand = extra_metadata.get("brandValue") if isinstance(extra_metadata.get("brandValue"), dict) else {}
    business_name = str(_deep_get(profile, ("businessInfo", "name"), ("companyInfo", "name"), fallback=tenant.display_name))
    industry = str(_deep_get(profile, ("businessInfo", "industry"), ("companyInfo", "industry"), fallback=tenant.business_type or "Business"))
    tagline = str(_deep_get(brand, ("brandTaglines", "primary_slogan"), fallback=f"Welcome to {business_name}"))
    vertical = normalize_site_vertical(tenant.vertical_packs)
    pages = _logical_pages(tenant_slug=tenant.slug, business_name=business_name, industry=industry, tagline=tagline, vertical=vertical, now=now)

    inserted_pages = 0
    for page in pages:
        result = database["site_pages"].update_one(
            {"tenant_slug": tenant.slug, "document_key": page["document_key"]},
            {"$setOnInsert": page},
            upsert=True,
        )
        inserted_pages += int(result.upserted_id is not None)

    registry = [
        ("hero-split", "Hero", "Editorial", "violet", _section("registry-hero", "hero.split", heading="Page headline", body="Page introduction", variant="editorial")),
        ("product-grid", "Product grid", "Commerce", "emerald", _section("registry-products", "product.grid", heading="Featured products", variant="cards", data_source={"kind": "catalog", "limit": 8})),
        ("story-feature", "Story feature", "Editorial", "violet", _section("registry-story", "story.feature", heading="Our story", body="Approved business story.")),
        ("trust-strip", "Trust signals", "Trust", "amber", _section("registry-trust", "trust.strip", heading="Why choose us")),
        ("newsletter", "Newsletter", "Conversion", "cyan", _section("registry-newsletter", "newsletter.form", heading="Stay connected", data_source={"kind": "form", "reference": "newsletter"})),
        ("rich-text", "Rich text", "Content", "blue", _section("registry-rich-text", "rich-text", heading="Content heading", body="Approved page content.")),
        ("policy", "Policy content", "Legal", "rose", _section("registry-policy", "policy.content", heading="Policy title", body="Approved policy content.", variant="legal")),
    ]
    
    for sort_order, (key, label, category, colour, section) in enumerate(registry):
        database["studio_section_registry"].update_one(
            {"key": key},
            {"$setOnInsert": {"key": key, "label": label, "category": category, "colour": colour, "section": section, "enabled": True, "sortOrder": sort_order, "createdAt": now}},
            upsert=True,
        )

    navigation = [{"title": "Home", "href": "/"}]
    if vertical == "ecommerce":
        navigation.append({"title": "Shop", "href": "/shop"})
    navigation.extend([{"title": "About", "href": "/about"}, {"title": "Contact", "href": "/contact"}])
    database["cms_menus"].update_one(
        {"key": "primary"},
        {"$setOnInsert": {
            "key": "primary",
            "title": "Primary navigation",
            "location": "primary",
            "schemaVersion": "2.0.0",
            "templateKey": "workspace-primary-menu",
            "presentation": {"desktopMode": "bar", "mobileMode": "accordion", "interaction": "hover", "alignment": "left"},
            "columns": [{"width": "1fr", "sections": [{"heading": "Explore", "links": navigation}]}],
            "isActive": True,
            "createdAt": now,
            "updatedAt": now,
        }},
        upsert=True,
    )

    categories = [str(item) for item in seed.get("categories", []) if str(item).strip()]
    attributes = [str(item) for item in seed.get("attributes", []) if str(item).strip()]
    for name in categories:
        database["commerce_categories"].update_one(
            {"slug": _slug(name, "category")},
            {
                "$setOnInsert": {
                    "name": name,
                    "slug": _slug(name, "category"),
                    "type": "category",
                    "pageStatus": "draft",
                    "source": "onboarding",
                    "createdAt": now,
                    "updatedAt": now,
                }
            },
            upsert=True,
        )
    for name in attributes:
        database["commerce_attribute_definitions"].update_one(
            {"key": _slug(name, "attribute")},
            {"$setOnInsert": {"key": _slug(name, "attribute"), "label": name, "dataType": "text", "filterable": True, "source": "onboarding", "createdAt": now, "updatedAt": now}},
            upsert=True,
        )

    # Generated catalogue samples are optional.  The workspace initializer is
    # also used by deterministic provisioning and re-sync paths, where silently
    # adding products/categories would change the tenant's requested catalogue
    # and make repeated initialization non-hermetic.  Callers that want demo
    # catalogue content must opt in explicitly.
    if seed.get("generateCatalogSamples") is True:
        try:
            seed_business_type_data(database, tenant.business_type, tenant.slug, str(tenant.id))
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Failed to seed business type data during onboarding")

    database["site_pages"].create_index([("document_key", 1)], name="idx_studio_page_key")
    database["site_pages"].create_index([("route", 1)], name="idx_studio_page_route")
    database["studio_section_registry"].create_index([("key", 1)], unique=True, name="uq_studio_section_registry_key")
    state = {
        "documentKey": "website-workspace",
        "tenantId": str(tenant.id),
        "tenantSlug": tenant.slug,
        "status": "ready",
        "seedVersion": WORKSPACE_SEED_VERSION,
        "vertical": vertical,
        "database": tenant.mongo_db_name,
        "pageKeys": [page["document_key"] for page in pages],
        "pageCount": _count(database["site_pages"]),
        "insertedPageCount": inserted_pages,
        "sectionRegistryCount": _count(database["studio_section_registry"]),
        "productCount": _count(database["commerce_products"]),
        "categoryCount": _count(database["commerce_categories"]),
        "attributeCount": _count(database["commerce_attribute_definitions"]),
        "source": "onboarding_database_initializer",
        "updatedAt": now,
    }
    database["website_workspace_state"].update_one(
        {"documentKey": "website-workspace"},
        {"$set": state, "$setOnInsert": {"createdAt": now}},
        upsert=True,
    )
    return state
