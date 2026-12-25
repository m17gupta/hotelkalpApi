"""
services/config_service.py
--------------------------
ConfigService — serves hierarchical taxonomy data to the frontend cascading
selection UI via GET /api/config/categories?type=<level>&parent_id=<id>.

Levels supported:
    1. industry          → top-level industries (no parent)
    2. business_type     → sub-types of an industry  (parent_id = industry.id)
    3. product_category  → leaf categories          (parent_id = business_type.id)

If the kalpdee_master DB is empty, rich fallback data is returned so the
frontend wizard always has something to show.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from motor.motor_asyncio import AsyncIOMotorDatabase
from bson import ObjectId
from bson.errors import InvalidId

from app.modules.ai_dashboard.repositories.config_repo import ConfigRepository
from app.modules.ai_dashboard.schemas.onboarding import CategoryItem, BusinessDataResponse, BusinessDataItem

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Fallback Taxonomy (3 levels)
# Seed kalpdee_master with the same shape to use live data.
# ─────────────────────────────────────────────────────────────────────────────

FALLBACK: Dict[str, List[Dict[str, Any]]] = {
    # ── Level 1: Industries ──────────────────────────────────────────────────
    "industry": [
        {"id": "ecommerce",   "label": "E-Commerce",           "icon": "🛒"},
        {"id": "healthcare",  "label": "Healthcare",            "icon": "🏥"},
        {"id": "saas",        "label": "Tech & SaaS",           "icon": "💻"},
        {"id": "realestate",  "label": "Real Estate",           "icon": "🏢"},
        {"id": "edtech",      "label": "EdTech",                "icon": "🎓"},
        {"id": "fintech",     "label": "FinTech",               "icon": "💳"},
        {"id": "logistics",   "label": "Logistics & Supply",    "icon": "🚚"},
        {"id": "hospitality", "label": "Hospitality",           "icon": "🏨"},
        {"id": "media",       "label": "Media & Entertainment", "icon": "🎬"},
    ],

    # ── Level 2: Business Types (keyed by industry.id) ───────────────────────
    "business_type": {  # type: ignore[assignment]
        "ecommerce":   [
            {"id": "clothing",     "label": "Clothing & Apparel",   "icon": "👕"},
            {"id": "electronics",  "label": "Electronics",          "icon": "📱"},
            {"id": "grocery",      "label": "Grocery & FMCG",       "icon": "🛍️"},
            {"id": "beauty",       "label": "Beauty & Personal Care","icon": "💄"},
            {"id": "home_decor",   "label": "Home & Decor",         "icon": "🏠"},
        ],
        "healthcare":  [
            {"id": "clinic",       "label": "Clinic / Hospital",    "icon": "🏥"},
            {"id": "pharmacy",     "label": "Pharmacy",             "icon": "💊"},
            {"id": "wellness",     "label": "Wellness & Fitness",   "icon": "🧘"},
            {"id": "diagnostics",  "label": "Diagnostics & Lab",    "icon": "🔬"},
        ],
        "saas":        [
            {"id": "b2b_saas",     "label": "B2B SaaS",             "icon": "🏗️"},
            {"id": "ai_ml",        "label": "AI / ML Platform",     "icon": "🤖"},
            {"id": "devtools",     "label": "Developer Tools",      "icon": "🛠️"},
            {"id": "crm",          "label": "CRM / ERP",            "icon": "📊"},
        ],
        "realestate":  [
            {"id": "residential",  "label": "Residential",          "icon": "🏡"},
            {"id": "commercial",   "label": "Commercial",           "icon": "🏬"},
            {"id": "prop_mgmt",    "label": "Property Management",  "icon": "🔑"},
        ],
        "edtech":      [
            {"id": "k12",          "label": "K-12 Education",       "icon": "📚"},
            {"id": "higher_ed",    "label": "Higher Education",     "icon": "🎓"},
            {"id": "skills",       "label": "Skill Development",    "icon": "🏆"},
            {"id": "test_prep",    "label": "Test Prep",            "icon": "✏️"},
        ],
        "fintech":     [
            {"id": "payments",     "label": "Payments",             "icon": "💳"},
            {"id": "lending",      "label": "Lending / NBFC",       "icon": "🏦"},
            {"id": "insurance",    "label": "Insurance",            "icon": "🛡️"},
            {"id": "wealthtech",   "label": "Wealth Management",    "icon": "📈"},
        ],
        "logistics":   [
            {"id": "last_mile",    "label": "Last-Mile Delivery",   "icon": "🛵"},
            {"id": "warehousing",  "label": "Warehousing",          "icon": "🏭"},
            {"id": "freight",      "label": "Freight & Cargo",      "icon": "🚢"},
        ],
        "hospitality": [
            {"id": "hotel",        "label": "Hotel / Resort",       "icon": "🏨"},
            {"id": "restaurant",   "label": "Restaurant / QSR",     "icon": "🍽️"},
            {"id": "travel",       "label": "Travel Agency",        "icon": "✈️"},
        ],
        "media":       [
            {"id": "streaming",    "label": "Streaming Platform",   "icon": "📺"},
            {"id": "news_media",   "label": "News & Publishing",    "icon": "📰"},
            {"id": "gaming",       "label": "Gaming",               "icon": "🎮"},
            {"id": "creator",      "label": "Creator Economy",      "icon": "🎥"},
        ],
    },

    # ── Level 3: Product Categories (keyed by business_type.id) ─────────────
    "product_category": {  # type: ignore[assignment]
        "clothing":    [
            {"id": "mens_wear",   "label": "Men's Wear",         "icon": "👔"},
            {"id": "womens_wear", "label": "Women's Wear",       "icon": "👗"},
            {"id": "kids_wear",   "label": "Kids' Wear",         "icon": "🧒"},
            {"id": "sports_wear", "label": "Sports & Activewear","icon": "🏃"},
        ],
        "electronics": [
            {"id": "smartphones", "label": "Smartphones",        "icon": "📱"},
            {"id": "laptops",     "label": "Laptops & PCs",      "icon": "💻"},
            {"id": "home_appliances","label":"Home Appliances",  "icon": "🏠"},
            {"id": "wearables",   "label": "Wearables",          "icon": "⌚"},
        ],
        "grocery":     [
            {"id": "fresh_produce","label": "Fresh Produce",     "icon": "🥦"},
            {"id": "dairy",       "label": "Dairy & Eggs",       "icon": "🥛"},
            {"id": "snacks",      "label": "Snacks & Beverages", "icon": "🍫"},
            {"id": "staples",     "label": "Staples & Grains",   "icon": "🌾"},
        ],
        "b2b_saas":    [
            {"id": "hr_payroll",  "label": "HR & Payroll",       "icon": "👥"},
            {"id": "accounting",  "label": "Accounting",         "icon": "📒"},
            {"id": "project_mgmt","label": "Project Management", "icon": "📋"},
            {"id": "analytics",   "label": "Analytics",          "icon": "📊"},
        ],
        "payments":    [
            {"id": "pg",          "label": "Payment Gateway",    "icon": "💳"},
            {"id": "pos",         "label": "POS Systems",        "icon": "🖥️"},
            {"id": "upi",         "label": "UPI / Wallets",      "icon": "📲"},
        ],
        "hotel":       [
            {"id": "luxury",      "label": "Luxury",             "icon": "✨"},
            {"id": "budget",      "label": "Budget / Economy",   "icon": "🏷️"},
            {"id": "boutique",    "label": "Boutique",           "icon": "🌸"},
        ],
        "streaming":   [
            {"id": "svod",        "label": "Subscription (SVOD)","icon": "📺"},
            {"id": "avod",        "label": "Ad-Supported (AVOD)","icon": "📣"},
            {"id": "live",        "label": "Live Events",        "icon": "🎙️"},
        ],
        # … other business types default to empty list → no level-3 shown
    },
}


def _normalise(doc: Dict[str, Any], parent_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Normalise a raw MongoDB document to the CategoryItem shape.
    Handles various field-name conventions.
    """
    label = (
        doc.get("label") or doc.get("name") or doc.get("title")
        or doc.get("industry_name") or doc.get("business_type_name")
        or str(doc.get("_id", "unknown"))
    )
    doc_id = str(doc.get("_id")) if "_id" in doc else (
        doc.get("id") or doc.get("slug")
        or label.lower().replace(" ", "_").replace("&", "and")
    )
    return {
        "id":        doc_id,
        "label":     label,
        "icon":      doc.get("icon", ""),
        "parent_id": doc.get("parent_id") or parent_id,
    }


class ConfigService:
    """
    Serves hierarchical taxonomy data to frontend React Flow nodes.

    Instantiated per-request via FastAPI Dependency Injection.
    """

    def __init__(self, db: AsyncIOMotorDatabase):
        self._repo = ConfigRepository(db)

    async def get_categories(
        self,
        category_type: str,
        parent_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Generic cascading fetch for any taxonomy level.

        Args:
            category_type : 'industry' | 'business_type' | 'product_category'
            parent_id     : id of the parent item (required for levels 2 & 3)

        Returns:
            List of CategoryItem-shaped dicts.
        """
        # ── Try live DB first ────────────────────────────────────────────────
        try:
            raw = await self._repo.get_by_type(category_type, parent_id)
        except Exception as exc:
            logger.warning("DB error for type=%s parent=%s: %s — using fallback",
                           category_type, parent_id, exc)
            raw = []

        if raw:
            return [_normalise(doc, parent_id) for doc in raw]

        # ── Fallback ─────────────────────────────────────────────────────────
        logger.info("No DB data for type=%s parent=%s — using fallback.",
                    category_type, parent_id)

        fallback = FALLBACK.get(category_type, [])

        # Level 2 & 3 fallback is a dict keyed by parent_id
        if isinstance(fallback, dict):
            pid = parent_id or ""
            items = fallback.get(pid, [])  # type: ignore[call-overload]
            
            # If no items found, it might be because 'pid' is a live DB ObjectId,
            # but our fallback dictionary expects slugs like "ecommerce" or "healthcare".
            # We can look up the parent document to derive its generic slug.
            if not items and category_type == "business_type" and pid:
                try:
                    from bson import ObjectId
                    ind_doc = await self._repo._db.industry_type.find_one({"_id": ObjectId(pid)})
                    if ind_doc:
                        ind_name = ind_doc.get("name") or ind_doc.get("label") or ""
                        slug = ind_name.lower().replace(" ", "_").replace("&", "and")
                        items = fallback.get(slug, [])
                        
                        # Alias map: if DB name yields a slug we don't strictly have in fallback
                        if not items:
                            alias_map = {
                                "retail": "ecommerce",
                                "apparel_and_clothing": "ecommerce",
                                "technology": "saas",
                                "healthcare_and_medical_services": "healthcare",
                                "real_estate": "realestate",
                                "hospitality_tourism": "hospitality",
                                "hospitality_and_tourism": "hospitality",
                            }
                            if slug in alias_map:
                                items = fallback.get(alias_map[slug], [])
                except Exception:
                    pass

            return [{**item, "parent_id": parent_id} for item in items]

        # Level 1 — flat list
        return list(fallback)

    # ── Backward-compatible method (used by old /api/config/industries) ──────
    async def get_industries(self) -> List[Dict[str, Any]]:
        return await self.get_categories("industry")

    async def get_business_data(self, business_type_id: str) -> BusinessDataResponse:
        """
        Fetches Attributes, Products, and Variants for a given business type ID.
        This provides live display data for the Logical Component nodes in the frontend.
        """
        resp = BusinessDataResponse()
        
        try:
            bt_oid = ObjectId(business_type_id)
        except InvalidId:
            logger.warning(f"Invalid business_type_id: {business_type_id}")
            return resp

        db = self._repo._db
        
        # 1. Attributes
        bt_doc = await db.business_type.find_one({"_id": bt_oid})
        if bt_doc:
            attr_ids = bt_doc.get("attributes", [])
            if attr_ids:
                attr_oids = []
                for a in attr_ids:
                    try: attr_oids.append(ObjectId(a))
                    except InvalidId: pass
                
                if attr_oids:
                    attrs = await db.product_attributes.find({"_id": {"$in": attr_oids}}).to_list(None)
                    for a in attrs:
                        resp.attributes.append(BusinessDataItem(
                            id=str(a["_id"]),
                            label=a.get("name", ""),
                            icon=a.get("icon", "List")
                        ))

        # 2. Products (requires going through product_categories first)
        pc_cursor = db.product_categories.find({
            "$or": [
                {"categoryId": bt_oid}, {"categoryId": str(bt_oid)},
                {"parent_id": bt_oid}, {"parent_id": str(bt_oid)},
                {"business_type_id": bt_oid}, {"business_type_id": str(bt_oid)}
            ]
        })
        pcs = await pc_cursor.to_list(None)
        pc_oids = [pc["_id"] for pc in pcs]
        pc_strs = [str(pc["_id"]) for pc in pcs]
        
        prod_oids = []
        if pc_oids or pc_strs:
            prods = await db.products.find({
                "$or": [
                    {"categories": {"$in": pc_oids}},
                    {"categories": {"$in": pc_strs}},
                    {"allcategories": {"$in": pc_oids}},
                    {"allcategories": {"$in": pc_strs}}
                ]
            }).to_list(None)
            
            for p in prods:
                prod_oids.append(p["_id"])
                resp.products.append(BusinessDataItem(
                    id=str(p["_id"]),
                    label=p.get("title", ""),
                    icon=p.get("icon", "Box"),
                    price=str(p.get("basePrice", ""))
                ))
        
        # 3. Variants
        if prod_oids:
            vars_list = await db.product_variants.find({
                "productId": {"$in": prod_oids}
            }).to_list(None)
            
            for v in vars_list:
                label = v.get("sku", "Unknown Variant")
                # Try to make a friendly label from attributes
                v_attrs = v.get("attributes", [])
                if v_attrs:
                    vals = [str(a.get("value", "")) for a in v_attrs if "value" in a]
                    if vals:
                        label = f"{v.get('sku')} ({', '.join(vals)})"

                resp.variants.append(BusinessDataItem(
                    id=str(v["_id"]),
                    label=label,
                    icon="Tags",
                    price=str(v.get("price", "")),
                    stock=v.get("stock", 0)
                ))

        return resp

