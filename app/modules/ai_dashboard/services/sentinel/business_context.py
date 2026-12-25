from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient

from app.modules.ai_dashboard.core.config import settings


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_str(value: Any) -> str:
    return str(value or "").strip()


def _normalize_industry(value: Any) -> str:
    raw = _safe_str(value)
    if not raw:
        return "business"
    return raw.replace("_", " ")


def _looks_like_next_step_query(user_text: str) -> bool:
    text = _safe_str(user_text).lower()
    if len(text) < 18:
        return True
    trigger_phrases = (
        "what next",
        "next step",
        "where do i start",
        "what should i do",
        "suggest next",
        "plan next",
    )
    return any(trigger in text for trigger in trigger_phrases)


def _contains_any(text: str, options: tuple[str, ...]) -> bool:
    return any(item in text for item in options)


def _infer_primary_deliverable(user_text: str) -> str:
    text = _safe_str(user_text).lower()
    if _contains_any(text, ("logo", "brand kit", "brand identity", "brand guide")):
        return "brand_system"
    if _contains_any(text, ("ui kit", "design system", "component library")):
        return "design_system"
    if _contains_any(text, ("dashboard", "admin panel", "analytics panel")):
        return "dashboard_ui"
    if _contains_any(text, ("ecommerce", "product listing", "checkout", "cart")):
        return "ecommerce_website"
    if _contains_any(text, ("website", "web page", "landing page", "homepage", "portfolio")):
        return "website"
    if _contains_any(text, ("prompt", "prompt engineering", "system prompt")):
        return "prompt_only"
    return "digital_experience"


def _infer_target_audience(user_text: str) -> str:
    text = _safe_str(user_text).lower()
    if _contains_any(text, ("investor", "b2b", "enterprise", "ceo", "founder")):
        return "decision_makers"
    if _contains_any(text, ("student", "learner", "course", "academy")):
        return "students"
    if _contains_any(text, ("shopper", "customer", "buyer", "retail")):
        return "buyers"
    if _contains_any(text, ("developer", "engineer", "technical")):
        return "developers"
    return "general_audience"


def _infer_tone(user_text: str) -> str:
    text = _safe_str(user_text).lower()
    if _contains_any(text, ("luxury", "premium", "elegant", "high-end")):
        return "premium"
    if _contains_any(text, ("minimal", "clean", "simple")):
        return "minimal"
    if _contains_any(text, ("bold", "vibrant", "edgy", "creative")):
        return "bold"
    if _contains_any(text, ("corporate", "professional", "formal")):
        return "professional"
    return "modern"


def _extract_page_targets(user_text: str) -> list[str]:
    text = _safe_str(user_text).lower()
    catalog = (
        ("home", "Home"),
        ("about", "About"),
        ("service", "Services"),
        ("product", "Products"),
        ("pricing", "Pricing"),
        ("contact", "Contact"),
        ("faq", "FAQ"),
        ("blog", "Blog"),
        ("career", "Careers"),
        ("dashboard", "Dashboard"),
    )
    pages = [label for key, label in catalog if key in text]
    deduped: list[str] = []
    for page in pages:
        if page not in deduped:
            deduped.append(page)
    return deduped[:8]


def _extract_quality_constraints(user_text: str) -> list[str]:
    text = _safe_str(user_text).lower()
    constraints: list[str] = []

    if _contains_any(text, ("mobile", "responsive", "all device")):
        constraints.append("mobile_first_responsive")
    if _contains_any(text, ("seo", "search ranking")):
        constraints.append("seo_ready_structure")
    if _contains_any(text, ("fast", "performance", "core web vitals", "lightweight")):
        constraints.append("performance_focused")
    if _contains_any(text, ("dark mode", "dark theme")):
        constraints.append("dark_mode_support")
    if _contains_any(text, ("animation", "motion", "interactive", "micro interaction")):
        constraints.append("meaningful_motion")
    if _contains_any(text, ("conversion", "lead", "cta", "sales")):
        constraints.append("conversion_optimized")
    if _contains_any(text, ("accessibility", "a11y", "wcag")):
        constraints.append("accessibility_considerations")
    if _contains_any(text, ("multi language", "i18n", "localization")):
        constraints.append("localization_ready")

    return constraints[:8]


def _context_brief(snapshot: dict[str, Any]) -> str:
    return (
        f"Tenant: {snapshot.get('tenant_id')}. "
        f"Website builds={snapshot.get('website_builds', 0)}, "
        f"Published websites={snapshot.get('published_websites', 0)}, "
        f"Products={snapshot.get('products_total', 0)}, "
        f"Categories={snapshot.get('categories_total', 0)}, "
        f"Orders={snapshot.get('orders_total', 0)}, "
        f"Pending orders={snapshot.get('pending_orders', 0)}, "
        f"AI training sources={snapshot.get('training_sources', 0)}, "
        f"Completed training runs={snapshot.get('training_completed_runs', 0)}."
    )


async def build_business_snapshot(
    *,
    client: AsyncIOMotorClient,
    tenant_id: str,
) -> dict[str, Any]:
    master_db = client[settings.MONGODB_DB]
    tenant_db = client[tenant_id]

    onboarded_task = master_db["onboarded_businesses"].find_one({"tenant_id": tenant_id})
    business_info_task = tenant_db["business_info"].find_one(sort=[("onboarded_at", -1)])
    brand_task = tenant_db["brand_settings"].find_one(sort=[("updated_at", -1)])

    products_count_task = tenant_db["products"].count_documents({})
    categories_count_task = tenant_db["categories"].count_documents({})
    orders_count_task = tenant_db["orders"].count_documents({})
    pending_orders_count_task = tenant_db["orders"].count_documents(
        {"status": {"$in": ["pending", "processing"]}}
    )
    website_builds_count_task = tenant_db["generated_websites"].count_documents({})
    published_websites_count_task = tenant_db["website_deployments"].count_documents(
        {"is_active": True, "status": "published"}
    )

    training_sources_count_task = master_db["ai_training_sources"].count_documents({"tenant_id": tenant_id})
    training_docs_count_task = master_db["ai_training_documents"].count_documents({"tenant_id": tenant_id})
    training_completed_runs_task = master_db["ai_training_runs"].count_documents(
        {"tenant_id": tenant_id, "status": "completed"}
    )
    training_active_runs_task = master_db["ai_training_runs"].count_documents(
        {"tenant_id": tenant_id, "status": {"$in": ["queued", "running"]}}
    )

    (
        onboarded,
        business_info,
        brand_info,
        products_total,
        categories_total,
        orders_total,
        pending_orders,
        website_builds,
        published_websites,
        training_sources,
        training_documents,
        training_completed_runs,
        training_active_runs,
    ) = await asyncio.gather(
        onboarded_task,
        business_info_task,
        brand_task,
        products_count_task,
        categories_count_task,
        orders_count_task,
        pending_orders_count_task,
        website_builds_count_task,
        published_websites_count_task,
        training_sources_count_task,
        training_docs_count_task,
        training_completed_runs_task,
        training_active_runs_task,
    )

    taxonomy = {}
    if isinstance(onboarded, dict) and isinstance(onboarded.get("taxonomy"), dict):
        taxonomy = dict(onboarded.get("taxonomy") or {})
    elif isinstance(business_info, dict) and isinstance(business_info.get("taxonomy"), dict):
        taxonomy = dict(business_info.get("taxonomy") or {})

    company_name = ""
    if isinstance(onboarded, dict):
        company_name = _safe_str(onboarded.get("company_name"))
    if not company_name and isinstance(business_info, dict):
        company_name = _safe_str(business_info.get("company_name"))
    if not company_name:
        company_name = tenant_id

    primary_domain = ""
    if isinstance(onboarded, dict):
        primary_domain = _safe_str(onboarded.get("primary_domain"))
    if not primary_domain and isinstance(business_info, dict):
        primary_domain = _safe_str(business_info.get("primary_domain"))

    return {
        "tenant_id": tenant_id,
        "connected": True,
        "snapshot_at": _now_iso(),
        "company_name": company_name,
        "primary_domain": primary_domain,
        "industry": _safe_str(taxonomy.get("industry")),
        "business_type": _safe_str(taxonomy.get("business_type")),
        "product_category": _safe_str(taxonomy.get("product_category")),
        "primary_color": _safe_str((brand_info or {}).get("primary_color")),
        "accent_color": _safe_str((brand_info or {}).get("accent_color")),
        "onboarded": bool(onboarded or business_info),
        "products_total": int(products_total or 0),
        "categories_total": int(categories_total or 0),
        "orders_total": int(orders_total or 0),
        "pending_orders": int(pending_orders or 0),
        "website_builds": int(website_builds or 0),
        "published_websites": int(published_websites or 0),
        "training_sources": int(training_sources or 0),
        "training_documents": int(training_documents or 0),
        "training_completed_runs": int(training_completed_runs or 0),
        "training_active_runs": int(training_active_runs or 0),
    }


def build_next_actions(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    tenant_id = _safe_str(snapshot.get("tenant_id"))
    company_name = _safe_str(snapshot.get("company_name")) or tenant_id or "this business"
    industry = _normalize_industry(snapshot.get("industry"))
    product_category = _safe_str(snapshot.get("product_category")) or "core offerings"

    products_total = int(snapshot.get("products_total") or 0)
    categories_total = int(snapshot.get("categories_total") or 0)
    orders_total = int(snapshot.get("orders_total") or 0)
    website_builds = int(snapshot.get("website_builds") or 0)
    published_websites = int(snapshot.get("published_websites") or 0)
    training_sources = int(snapshot.get("training_sources") or 0)
    training_completed_runs = int(snapshot.get("training_completed_runs") or 0)

    actions: list[dict[str, Any]] = []

    if website_builds == 0:
        actions.append(
            {
                "id": "website_generate",
                "priority": 1,
                "title": "Generate business website",
                "reason": "No generated website build found for this tenant.",
                "route": f"/workspace/{tenant_id}/website" if tenant_id else "/workspace",
                "prompt": (
                    f"Create a conversion-focused website for {company_name} in {industry}. "
                    "Include Home, About, Services, Products, and Contact pages with clear CTAs. "
                    f"Highlight {product_category}, trust signals, and lead capture."
                ),
            }
        )
    elif published_websites == 0:
        actions.append(
            {
                "id": "website_publish_readiness",
                "priority": 2,
                "title": "Prepare website publish plan",
                "reason": "Website build exists but no active published deployment.",
                "route": f"/workspace/{tenant_id}/website" if tenant_id else "/workspace",
                "prompt": (
                    f"Audit the latest generated website for {company_name}, summarize QA gaps, "
                    "and produce a publish-ready checklist for staging and production."
                ),
            }
        )

    if categories_total == 0:
        actions.append(
            {
                "id": "catalog_categories",
                "priority": 3,
                "title": "Create product categories",
                "reason": "No categories found in tenant DB.",
                "route": f"/workspace/{tenant_id}/categories" if tenant_id else "/workspace",
                "prompt": (
                    f"Define a category taxonomy for {company_name} ({industry}) so products can be organized, "
                    "filtered, and shown clearly on the website."
                ),
            }
        )

    if products_total == 0:
        actions.append(
            {
                "id": "catalog_products",
                "priority": 4,
                "title": "Seed initial product catalog",
                "reason": "No products found in tenant DB.",
                "route": f"/workspace/{tenant_id}/products" if tenant_id else "/workspace",
                "prompt": (
                    f"Create an initial product catalog for {company_name}. Include name, SKU, price, stock, "
                    "category mapping, and short conversion-friendly descriptions."
                ),
            }
        )

    if orders_total == 0:
        actions.append(
            {
                "id": "orders_bootstrap",
                "priority": 5,
                "title": "Validate checkout and order flow",
                "reason": "No orders available yet.",
                "route": f"/workspace/{tenant_id}/orders" if tenant_id else "/workspace",
                "prompt": (
                    "Create a test order workflow: sample order creation, status transitions "
                    "(pending -> processing -> completed), and dashboard KPIs for order monitoring."
                ),
            }
        )

    if training_sources == 0:
        actions.append(
            {
                "id": "ai_training_sources",
                "priority": 6,
                "title": "Connect AI knowledge sources",
                "reason": "No AI training source configured yet.",
                "route": f"/workspace/{tenant_id}/knowledge" if tenant_id else "/ai-training",
                "prompt": (
                    f"Set up AI training for {company_name}: connect GitHub/docs, map agent personas, "
                    "and define ingestion + validation stages before production usage."
                ),
            }
        )
    elif training_completed_runs == 0:
        actions.append(
            {
                "id": "ai_training_run",
                "priority": 7,
                "title": "Run first complete agent training",
                "reason": "Sources exist but no completed training run.",
                "route": f"/workspace/{tenant_id}/knowledge" if tenant_id else "/ai-training",
                "prompt": (
                    "Run a full agent training cycle with chunking, indexing, retrieval validation, "
                    "and report the quality metrics plus next tuning steps."
                ),
            }
        )

    if not actions:
        actions.append(
            {
                "id": "growth_optimization",
                "priority": 8,
                "title": "Optimize growth and automation",
                "reason": "Core setup is present; move to optimization.",
                "route": f"/workspace/{tenant_id}" if tenant_id else "/home",
                "prompt": (
                    f"Analyze {company_name} performance across catalog, orders, website, and trained agents. "
                    "Return a 30-day growth roadmap with high-impact automation opportunities."
                ),
            }
        )

    actions.sort(key=lambda item: int(item.get("priority") or 999))
    return actions


def resolve_generation_prompt(
    *,
    user_text: str,
    snapshot: dict[str, Any] | None,
    actions: list[dict[str, Any]] | None,
) -> tuple[str, dict[str, Any]]:
    clean_user_text = _safe_str(user_text)
    recommendations = actions or []
    context = snapshot or {}

    meta = {
        "used_dynamic_seed_prompt": False,
        "attached_business_context": False,
        "intent_profile": {},
    }

    if recommendations and _looks_like_next_step_query(clean_user_text):
        clean_user_text = _safe_str(recommendations[0].get("prompt")) or clean_user_text
        meta["used_dynamic_seed_prompt"] = True

    deliverable = _infer_primary_deliverable(clean_user_text)
    audience = _infer_target_audience(clean_user_text)
    tone = _infer_tone(clean_user_text)
    pages = _extract_page_targets(clean_user_text)
    constraints = _extract_quality_constraints(clean_user_text)

    dynamic_lines = [
        "Sentinel Dynamic Generation Context:",
        f"- deliverable: {deliverable}",
        f"- audience: {audience}",
        f"- tone: {tone}",
        f"- pages: {', '.join(pages) if pages else 'auto'}",
        f"- quality_constraints: {', '.join(constraints) if constraints else 'standard_quality'}",
    ]
    if recommendations:
        top_titles = [str(item.get("title") or "").strip() for item in recommendations[:3]]
        top_titles = [item for item in top_titles if item]
        if top_titles:
            dynamic_lines.append(f"- top_recommendations: {' | '.join(top_titles)}")

    if context:
        context_block = _context_brief(context)
        dynamic_lines.append("Business Context Snapshot:")
        dynamic_lines.append(context_block)
        meta["attached_business_context"] = True

    dynamic_lines.extend(
        [
            "Original User Request:",
            clean_user_text,
        ]
    )

    meta["intent_profile"] = {
        "deliverable": deliverable,
        "audience": audience,
        "tone": tone,
        "pages": pages,
        "quality_constraints": constraints,
    }

    return "\n".join(dynamic_lines).strip(), meta
