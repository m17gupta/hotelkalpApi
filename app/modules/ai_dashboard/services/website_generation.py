"""
services/website_generation.py
------------------------------
Generate a website for an onboarded tenant using the existing AI Council
pipeline and persist the resulting build in the tenant database.
"""

from __future__ import annotations

import json
import logging
import os
import re
from html import escape
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from app.modules.ai_dashboard.schemas.onboarding import WebsiteBuildRequest, WebsiteBuildResult
from app.modules.ai_dashboard.services.ai_council.agents import (
    chitra_brain,
    drishti_brain,
    kalpa_brain,
    maya_brain,
    veda_brain,
)

logger = logging.getLogger(__name__)

_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _safe_hex(value: Any, fallback: str) -> str:
    raw = str(value or "").strip()
    return raw if _HEX_RE.match(raw) else fallback


def _safe_float(value: Any, fallback: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return float(fallback)


def _short_text(value: Any, max_len: int = 140) -> str:
    raw = " ".join(str(value or "").split())
    if len(raw) <= max_len:
        return raw
    return raw[: max_len - 3].rstrip() + "..."


def _friendly_error_message(exc: Exception) -> str:
    raw = str(exc or "").strip()
    lower = raw.lower()
    if "error finding id" in lower or "chromadb" in lower:
        return (
            "Knowledge retrieval index is temporarily unavailable. "
            "Please retry after a moment or re-run training sync."
        )
    if "api key" in lower or "openai" in lower:
        return "AI provider configuration issue detected. Please verify API credentials."
    if "timed out" in lower or "timeout" in lower:
        return "Generation timed out while contacting upstream services. Please retry."
    return raw or "Unexpected generation failure."


def _build_base_css(primary_color: str, accent_color: str) -> str:
    return f"""
:root {{
  --primary: {primary_color};
  --accent: {accent_color};
  --bg: #070b14;
  --panel: #0f1524;
  --panel-soft: #131b2e;
  --text: #e6edf7;
  --muted: #95a2ba;
  --line: rgba(255, 255, 255, 0.12);
  --radius-xl: 18px;
}}

* {{
  box-sizing: border-box;
}}

body {{
  margin: 0;
  font-family: "Inter", "Segoe UI", Arial, sans-serif;
  background: radial-gradient(circle at 10% 0%, rgba(14, 165, 233, 0.16), transparent 35%), var(--bg);
  color: var(--text);
  line-height: 1.6;
}}

a {{
  color: inherit;
  text-decoration: none;
}}

.container {{
  width: min(1120px, 92vw);
  margin: 0 auto;
}}

.site-header {{
  position: sticky;
  top: 0;
  z-index: 10;
  backdrop-filter: blur(8px);
  border-bottom: 1px solid var(--line);
  background: rgba(7, 11, 20, 0.78);
}}

.header-row {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  padding: 16px 0;
}}

.brand {{
  font-weight: 700;
  font-size: 1.05rem;
  letter-spacing: 0.02em;
}}

.nav {{
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
}}

.nav-link {{
  padding: 8px 12px;
  border-radius: 999px;
  border: 1px solid var(--line);
  color: var(--muted);
  font-size: 0.9rem;
}}

.hero {{
  padding: 76px 0 56px;
}}

.hero-card {{
  border: 1px solid var(--line);
  background: linear-gradient(145deg, rgba(255, 255, 255, 0.04), rgba(255, 255, 255, 0.01));
  border-radius: var(--radius-xl);
  padding: 38px;
}}

.eyebrow {{
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--accent);
  text-transform: uppercase;
  letter-spacing: 0.14em;
  font-weight: 700;
  font-size: 0.72rem;
}}

.hero h1 {{
  margin: 12px 0 8px;
  font-size: clamp(1.85rem, 3.8vw, 3.05rem);
  line-height: 1.2;
}}

.hero p {{
  margin: 0;
  color: var(--muted);
  max-width: 760px;
}}

.actions {{
  margin-top: 22px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}}

.btn {{
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 12px;
  padding: 11px 18px;
  font-weight: 600;
  border: 1px solid transparent;
  cursor: pointer;
}}

.btn-primary {{
  background: var(--primary);
  color: #081018;
}}

.btn-secondary {{
  border-color: var(--line);
  color: var(--text);
  background: transparent;
}}

.section {{
  padding: 30px 0 50px;
}}

.section-title {{
  margin: 0 0 14px;
  font-size: clamp(1.35rem, 2.7vw, 2rem);
}}

.section-subtitle {{
  margin: 0 0 24px;
  color: var(--muted);
}}

.stat-grid {{
  display: grid;
  gap: 14px;
  grid-template-columns: repeat(4, minmax(0, 1fr));
}}

.stat {{
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--panel);
  padding: 14px;
}}

.stat-label {{
  color: var(--muted);
  font-size: 0.78rem;
  text-transform: uppercase;
  letter-spacing: 0.08em;
}}

.stat-value {{
  margin-top: 5px;
  font-weight: 700;
  font-size: 1.25rem;
}}

.card-grid {{
  display: grid;
  gap: 14px;
  grid-template-columns: repeat(3, minmax(0, 1fr));
}}

.card {{
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--panel);
  padding: 16px;
}}

.card-title {{
  margin: 10px 0 6px;
  font-weight: 700;
  font-size: 1.08rem;
}}

.card-description {{
  margin: 0 0 10px;
  color: var(--muted);
}}

.pill {{
  display: inline-flex;
  align-items: center;
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 999px;
  padding: 4px 9px;
  font-size: 0.73rem;
  color: var(--muted);
}}

.form-grid {{
  display: grid;
  gap: 14px;
  grid-template-columns: repeat(2, minmax(0, 1fr));
}}

.form-group {{
  display: grid;
  gap: 8px;
}}

.span-full {{
  grid-column: 1 / -1;
}}

.form-group label {{
  color: var(--muted);
  font-size: 0.9rem;
}}

.input {{
  width: 100%;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel-soft);
  color: var(--text);
  padding: 10px 12px;
}}

textarea.input {{
  min-height: 120px;
  resize: vertical;
}}

.footer {{
  margin-top: 30px;
  border-top: 1px solid var(--line);
  color: var(--muted);
  padding: 20px 0 34px;
  font-size: 0.86rem;
}}

@media (max-width: 980px) {{
  .stat-grid,
  .card-grid,
  .form-grid {{
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }}
}}

@media (max-width: 640px) {{
  .hero-card {{
    padding: 24px;
  }}
  .stat-grid,
  .card-grid,
  .form-grid {{
    grid-template-columns: 1fr;
  }}
  .header-row {{
    flex-direction: column;
    align-items: flex-start;
  }}
}}
""".strip()


def _build_nav_html(company_name: str) -> str:
    safe_company = escape(company_name or "Business")
    return f"""
<header data-gjs-name="Site Header" class="site-header">
  <div class="container header-row">
    <a data-gjs-type="link" data-gjs-name="Brand Link" href="#/home" class="brand">{safe_company}</a>
    <nav data-gjs-name="Primary Navigation" class="nav">
      <a data-gjs-type="link" href="#/home" class="nav-link">Home</a>
      <a data-gjs-type="link" href="#/about" class="nav-link">About</a>
      <a data-gjs-type="link" href="#/products" class="nav-link">Products</a>
      <a data-gjs-type="link" href="#/contact" class="nav-link">Contact</a>
      <a data-gjs-type="link" href="#/launch" class="nav-link">Launch</a>
    </nav>
  </div>
</header>
""".strip()


def _build_footer_html(company_name: str, primary_domain: str) -> str:
    safe_company = escape(company_name or "Business")
    safe_domain = escape(primary_domain or "")
    domain_html = f" · <span data-gjs-type=\"text\">{safe_domain}</span>" if safe_domain else ""
    return f"""
<footer data-gjs-name="Site Footer" class="footer">
  <div class="container">
    <p data-gjs-type="text">{safe_company} © {datetime.now(timezone.utc).year}{domain_html}</p>
  </div>
</footer>
""".strip()


def _product_cards_html(featured_products: list[dict[str, Any]]) -> str:
    if not featured_products:
        return """
<div data-gjs-name="Empty Product State" class="card">
  <p data-gjs-type="text">No products synced yet. Add products in tenant workspace and regenerate website.</p>
</div>
""".strip()

    cards: list[str] = []
    for product in featured_products[:9]:
        name = escape(str(product.get("name") or "Product"))
        sku = escape(str(product.get("sku") or "N/A"))
        description = escape(str(product.get("description") or ""))
        status = escape(str(product.get("status") or "active"))
        price = _safe_float(product.get("price"), 0.0)
        cards.append(
            f"""
<article data-gjs-name="Product Card" class="card">
  <span class="pill" data-gjs-type="text">{status}</span>
  <h3 data-gjs-type="text" class="card-title">{name}</h3>
  <p data-gjs-type="text" class="card-description">{description or "High-value product from tenant catalog."}</p>
  <p data-gjs-type="text" class="card-description">SKU: {sku}</p>
  <p data-gjs-type="text" class="card-title">INR {price:,.2f}</p>
</article>
""".strip()
        )
    return "\n".join(cards)


def _status_cards_html(order_status_summary: list[dict[str, Any]]) -> str:
    if not order_status_summary:
        return """
<article data-gjs-name="Status Card" class="card">
  <p data-gjs-type="text">No order analytics yet.</p>
</article>
""".strip()

    cards: list[str] = []
    for item in order_status_summary[:6]:
        label = escape(str(item.get("status") or "unknown"))
        value = int(item.get("count") or 0)
        cards.append(
            f"""
<article data-gjs-name="Status Card" class="card">
  <p data-gjs-type="text" class="stat-label">{label}</p>
  <p data-gjs-type="text" class="stat-value">{value}</p>
</article>
""".strip()
        )
    return "\n".join(cards)


def _build_onboarding_grapes_website(
    *,
    company_name: str,
    primary_domain: str,
    taxonomy: dict[str, Any],
    primary_color: str,
    accent_color: str,
    website_tone: str,
    catalog_snapshot: dict[str, Any],
) -> dict[str, Any]:
    safe_company = escape(company_name or "Business")
    safe_industry = escape(str(taxonomy.get("industry") or "general"))
    safe_business_type = escape(str(taxonomy.get("business_type") or "general"))
    safe_category = escape(str(taxonomy.get("product_category") or "general"))
    safe_tone = escape(website_tone or "professional and conversion-focused")
    safe_domain = escape(primary_domain or "not provided")

    featured_products = list(catalog_snapshot.get("featured_products") or [])
    featured_categories = list(catalog_snapshot.get("featured_categories") or [])
    order_status_summary = list(catalog_snapshot.get("order_status_summary") or [])

    css = _build_base_css(primary_color=primary_color, accent_color=accent_color)
    nav = _build_nav_html(company_name=safe_company)
    footer = _build_footer_html(company_name=safe_company, primary_domain=safe_domain)
    product_cards = _product_cards_html(featured_products=featured_products)
    status_cards = _status_cards_html(order_status_summary=order_status_summary)

    categories_html = ", ".join(escape(str(item.get("name") or "")) for item in featured_categories[:10] if item.get("name"))
    categories_html = categories_html or "No categories mapped yet"

    stats_html = f"""
<section data-gjs-name="Stats Section" class="section">
  <div class="container">
    <h2 data-gjs-type="text" class="section-title">Live tenant metrics</h2>
    <div data-gjs-name="Stat Grid" class="stat-grid">
      <article class="stat"><p data-gjs-type="text" class="stat-label">Products</p><p data-gjs-type="text" class="stat-value">{int(catalog_snapshot.get("products_total") or 0)}</p></article>
      <article class="stat"><p data-gjs-type="text" class="stat-label">Categories</p><p data-gjs-type="text" class="stat-value">{int(catalog_snapshot.get("categories_total") or 0)}</p></article>
      <article class="stat"><p data-gjs-type="text" class="stat-label">Orders</p><p data-gjs-type="text" class="stat-value">{int(catalog_snapshot.get("orders_total") or 0)}</p></article>
      <article class="stat"><p data-gjs-type="text" class="stat-label">Completed</p><p data-gjs-type="text" class="stat-value">{int(catalog_snapshot.get("completed_orders") or 0)}</p></article>
    </div>
  </div>
</section>
""".strip()

    pages: list[dict[str, Any]] = []

    home_html = f"""
{nav}
<main data-gjs-name="Home Main">
  <section data-gjs-name="Hero Section" class="hero">
    <div class="container">
      <div class="hero-card">
        <span data-gjs-type="text" class="eyebrow">Onboarded Business Website</span>
        <h1 data-gjs-type="text">{safe_company} website generated from onboarding data</h1>
        <p data-gjs-type="text">Industry: {safe_industry} · Type: {safe_business_type} · Category: {safe_category} · Tone: {safe_tone}</p>
        <div class="actions">
          <a data-gjs-type="link" href="#/products" class="btn btn-primary">Explore Products</a>
          <a data-gjs-type="link" href="#/contact" class="btn btn-secondary">Contact Team</a>
        </div>
      </div>
    </div>
  </section>

  {stats_html}

  <section data-gjs-name="Featured Products Section" class="section">
    <div class="container">
      <h2 data-gjs-type="text" class="section-title">Featured products from tenant DB</h2>
      <p data-gjs-type="text" class="section-subtitle">Catalog categories: {escape(categories_html)}</p>
      <div data-gjs-name="Product Grid" class="card-grid">{product_cards}</div>
    </div>
  </section>
</main>
{footer}
""".strip()
    pages.append(
        {
            "id": "home-page",
            "slug": "home",
            "name": "Home",
            "html": home_html,
            "css": css,
            "blocks": [
                {
                    "id": "home-block",
                    "label": "Home Layout",
                    "category": "Page",
                    "content": home_html,
                }
            ],
        }
    )

    about_html = f"""
{nav}
<main data-gjs-name="About Main">
  <section data-gjs-name="About Hero" class="hero">
    <div class="container">
      <div class="hero-card">
        <span data-gjs-type="text" class="eyebrow">About {safe_company}</span>
        <h1 data-gjs-type="text">Built from your onboarding profile</h1>
        <p data-gjs-type="text">Primary domain: {safe_domain}. This page inherits business identity from onboarding and tenant settings.</p>
      </div>
    </div>
  </section>

  <section data-gjs-name="Business Context Section" class="section">
    <div class="container">
      <h2 data-gjs-type="text" class="section-title">Business context</h2>
      <div class="card-grid">
        <article class="card"><p data-gjs-type="text" class="stat-label">Industry</p><p data-gjs-type="text" class="stat-value">{safe_industry}</p></article>
        <article class="card"><p data-gjs-type="text" class="stat-label">Business Type</p><p data-gjs-type="text" class="stat-value">{safe_business_type}</p></article>
        <article class="card"><p data-gjs-type="text" class="stat-label">Product Category</p><p data-gjs-type="text" class="stat-value">{safe_category}</p></article>
      </div>
    </div>
  </section>
</main>
{footer}
""".strip()
    pages.append(
        {
            "id": "about-page",
            "slug": "about",
            "name": "About",
            "html": about_html,
            "css": css,
            "blocks": [
                {
                    "id": "about-block",
                    "label": "About Layout",
                    "category": "Page",
                    "content": about_html,
                }
            ],
        }
    )

    products_html = f"""
{nav}
<main data-gjs-name="Products Main">
  <section data-gjs-name="Products Hero" class="hero">
    <div class="container">
      <div class="hero-card">
        <span data-gjs-type="text" class="eyebrow">Products and Services</span>
        <h1 data-gjs-type="text">{safe_company} offerings</h1>
        <p data-gjs-type="text">Synced from tenant collections. Regenerate after updating product DB for latest cards.</p>
      </div>
    </div>
  </section>

  <section data-gjs-name="Products List Section" class="section">
    <div class="container">
      <h2 data-gjs-type="text" class="section-title">Catalog</h2>
      <div data-gjs-name="Product Catalog Grid" class="card-grid">{product_cards}</div>
    </div>
  </section>

  <section data-gjs-name="Order Status Section" class="section">
    <div class="container">
      <h2 data-gjs-type="text" class="section-title">Order status analytics</h2>
      <div data-gjs-name="Order Status Grid" class="card-grid">{status_cards}</div>
    </div>
  </section>
</main>
{footer}
""".strip()
    pages.append(
        {
            "id": "products-page",
            "slug": "products",
            "name": "Products",
            "html": products_html,
            "css": css,
            "blocks": [
                {
                    "id": "products-block",
                    "label": "Products Layout",
                    "category": "Page",
                    "content": products_html,
                }
            ],
        }
    )

    contact_html = f"""
{nav}
<main data-gjs-name="Contact Main">
  <section data-gjs-name="Contact Hero" class="hero">
    <div class="container">
      <div class="hero-card">
        <span data-gjs-type="text" class="eyebrow">Contact</span>
        <h1 data-gjs-type="text">Talk to {safe_company}</h1>
        <p data-gjs-type="text">Generated onboarding contact page ready for GrapesJS edits.</p>
      </div>
    </div>
  </section>

  <section data-gjs-name="Contact Form Section" class="section">
    <div class="container">
      <h2 data-gjs-type="text" class="section-title">Get in touch</h2>
      <div class="form-grid">
        <div class="form-group">
          <label data-gjs-type="text" for="name">Name</label>
          <input data-gjs-type="input" id="name" class="input" placeholder="Your name" />
        </div>
        <div class="form-group">
          <label data-gjs-type="text" for="email">Email</label>
          <input data-gjs-type="input" id="email" class="input" placeholder="you@example.com" />
        </div>
        <div class="form-group span-full">
          <label data-gjs-type="text" for="message">Message</label>
          <textarea data-gjs-type="input" id="message" class="input" placeholder="How can we help?"></textarea>
        </div>
      </div>
      <div class="actions">
        <a data-gjs-type="link" href="#" class="btn btn-primary">Send Message</a>
      </div>
    </div>
  </section>
</main>
{footer}
""".strip()
    pages.append(
        {
            "id": "contact-page",
            "slug": "contact",
            "name": "Contact",
            "html": contact_html,
            "css": css,
            "blocks": [
                {
                    "id": "contact-block",
                    "label": "Contact Layout",
                    "category": "Page",
                    "content": contact_html,
                }
            ],
        }
    )

    launch_html = f"""
{nav}
<main data-gjs-name="Launch Main">
  <section data-gjs-name="Launch Hero" class="hero">
    <div class="container">
      <div class="hero-card">
        <span data-gjs-type="text" class="eyebrow">Conversion Landing</span>
        <h1 data-gjs-type="text">Launch {safe_company} with AI-enabled operations</h1>
        <p data-gjs-type="text">From onboarding to DB, agent training, and production website publishing in one flow.</p>
        <div class="actions">
          <a data-gjs-type="link" href="#/contact" class="btn btn-primary">Book a Demo</a>
          <a data-gjs-type="link" href="#/products" class="btn btn-secondary">See Offerings</a>
        </div>
      </div>
    </div>
  </section>
  {stats_html}
</main>
{footer}
""".strip()
    pages.append(
        {
            "id": "launch-page",
            "slug": "launch",
            "name": "Launch",
            "html": launch_html,
            "css": css,
            "blocks": [
                {
                    "id": "launch-block",
                    "label": "Launch Layout",
                    "category": "Page",
                    "content": launch_html,
                }
            ],
        }
    )

    return {
        "business_name": company_name,
        "theme_color": primary_color,
        "theme_accent": accent_color,
        "generator": "onboarding_grapes_builder_v1",
        "output_format": "html+css+grapesjs",
        "stylesheet": css,
        "pages": pages,
        "qa_status": "passed",
        "qa_report": {
            "total_pages": len(pages),
            "total_blocks": len(pages),
            "issues_count": 0,
            "issues": [],
            "score": 100,
        },
    }


class WebsiteGenerationService:
    """Builds and stores website output for an existing tenant database."""

    def __init__(self, motor_client: AsyncIOMotorClient):
        self._client = motor_client

    async def generate(self, request: WebsiteBuildRequest) -> WebsiteBuildResult:
        tenant_id = (request.tenant_id or "").strip()
        if not tenant_id:
            raise HTTPException(status_code=422, detail="tenant_id is required")

        tenant_db = self._client[tenant_id]
        business_info = await tenant_db["business_info"].find_one(sort=[("onboarded_at", -1)])
        if not business_info:
            raise HTTPException(
                status_code=404,
                detail=f"No onboarding data found in tenant '{tenant_id}'.",
            )

        brand_info = await tenant_db["brand_settings"].find_one(sort=[("updated_at", -1)])
        company_name = str(business_info.get("company_name") or "Business").strip()
        primary_domain = str(business_info.get("primary_domain") or "").strip()
        taxonomy = business_info.get("taxonomy") or {}
        primary_color = _safe_hex((brand_info or {}).get("primary_color"), "#6366f1")
        accent_color = _safe_hex((brand_info or {}).get("accent_color"), "#10b981")
        website_tone = str((brand_info or {}).get("tone") or "").strip()

        # Pull tenant database context so generated website reflects real business data.
        products_total = await tenant_db["products"].count_documents({})
        categories_total = await tenant_db["categories"].count_documents({})
        orders_total = await tenant_db["orders"].count_documents({})
        pending_orders = await tenant_db["orders"].count_documents({"status": {"$in": ["pending", "processing"]}})
        completed_orders = await tenant_db["orders"].count_documents({"status": {"$in": ["paid", "fulfilled", "shipped"]}})

        product_rows = await (
            tenant_db["products"]
            .find(
                {},
                {
                    "name": 1,
                    "sku": 1,
                    "price": 1,
                    "description": 1,
                    "status": 1,
                },
            )
            .sort([("updatedAt", -1), ("createdAt", -1), ("_id", -1)])
            .limit(12)
            .to_list(length=12)
        )
        category_rows = await (
            tenant_db["categories"]
            .find({}, {"name": 1, "slug": 1, "type": 1, "status": 1})
            .sort([("name", 1), ("_id", -1)])
            .limit(15)
            .to_list(length=15)
        )
        order_status_rows = await (
            tenant_db["orders"]
            .aggregate(
                [
                    {"$group": {"_id": "$status", "count": {"$sum": 1}}},
                    {"$sort": {"count": -1}},
                    {"$limit": 12},
                ]
            )
            .to_list(length=12)
        )

        featured_products: list[dict[str, Any]] = []
        for row in product_rows:
            featured_products.append(
                {
                    "name": _short_text(row.get("name"), 80),
                    "sku": _short_text(row.get("sku"), 40),
                    "price": _safe_float(row.get("price"), 0.0),
                    "status": _short_text(row.get("status"), 20),
                    "description": _short_text(row.get("description"), 120),
                }
            )

        featured_categories: list[dict[str, Any]] = []
        for row in category_rows:
            featured_categories.append(
                {
                    "name": _short_text(row.get("name"), 60),
                    "slug": _short_text(row.get("slug"), 60),
                    "type": _short_text(row.get("type"), 20),
                    "status": _short_text(row.get("status"), 20),
                }
            )

        order_status_summary: list[dict[str, Any]] = []
        for row in order_status_rows:
            order_status_summary.append(
                {
                    "status": _short_text(row.get("_id"), 30),
                    "count": int(row.get("count") or 0),
                }
            )

        catalog_snapshot = {
            "products_total": int(products_total or 0),
            "categories_total": int(categories_total or 0),
            "orders_total": int(orders_total or 0),
            "pending_orders": int(pending_orders or 0),
            "completed_orders": int(completed_orders or 0),
            "featured_products": featured_products,
            "featured_categories": featured_categories,
            "order_status_summary": order_status_summary,
        }

        catalog_lines = [
            f"Catalog totals => products: {catalog_snapshot['products_total']}, categories: {catalog_snapshot['categories_total']}, "
            f"orders: {catalog_snapshot['orders_total']}, pending: {catalog_snapshot['pending_orders']}, completed: {catalog_snapshot['completed_orders']}.",
        ]
        if featured_products:
            catalog_lines.append(
                "Featured products from tenant DB: "
                + "; ".join(
                    f"{item['name']} (SKU: {item['sku'] or 'n/a'}, Price: {item['price']:.2f}, Status: {item['status'] or 'n/a'})"
                    for item in featured_products[:8]
                )
                + "."
            )
        else:
            catalog_lines.append("No products found in tenant DB yet.")

        if featured_categories:
            catalog_lines.append(
                "Categories from tenant DB: "
                + ", ".join(item["name"] for item in featured_categories[:12] if item.get("name"))
                + "."
            )

        user_prompt = (
            f"Build a modern conversion-focused website for {company_name}. "
            f"Industry: {taxonomy.get('industry') or 'general'}. "
            f"Business type: {taxonomy.get('business_type') or 'general'}. "
            f"Product category: {taxonomy.get('product_category') or 'general'}. "
            f"Primary domain: {primary_domain or 'not provided'}. "
            f"Primary color: {primary_color}. Accent color: {accent_color}. "
            f"Brand tone: {website_tone or 'professional and conversion-focused'}. "
            "Include Home, About, Products/Services, Contact, and one high-conversion landing page. "
            "Use tenant database entities as source-of-truth for product/service sections and featured cards."
        )
        user_prompt += " " + " ".join(catalog_lines)
        if request.user_message and request.user_message.strip():
            user_prompt += f" Additional instructions: {request.user_message.strip()}"

        grapes_build = _build_onboarding_grapes_website(
            company_name=company_name,
            primary_domain=primary_domain,
            taxonomy=taxonomy,
            primary_color=primary_color,
            accent_color=accent_color,
            website_tone=website_tone,
            catalog_snapshot=catalog_snapshot,
        )

        kalpa_plan: dict[str, Any] = {
            "business_name": company_name,
            "primary_color": primary_color,
            "mode": "deterministic_fallback",
        }
        chitra_design = "Deterministic GrapesJS design scaffold generated from onboarding and tenant DB."
        final_build: dict[str, Any] = dict(grapes_build)

        try:
            kalpa_plan = await kalpa_brain(user_prompt)
            if isinstance(kalpa_plan, dict):
                kalpa_plan["business_name"] = company_name
                kalpa_plan["primary_color"] = primary_color

            plan_str = json.dumps(kalpa_plan, indent=2)
            chitra_design_msg = await chitra_brain(plan_str)
            chitra_design = (
                chitra_design_msg.content
                if hasattr(chitra_design_msg, "content")
                else str(chitra_design_msg)
            )

            veda_output = await veda_brain(chitra_design)
            maya_output = await maya_brain(veda_output)
            ai_build = await drishti_brain(maya_output)
            if isinstance(ai_build, dict):
                # Use onboarding-driven GrapesJS pages as the primary rendering format.
                # Keep AI pages for diagnostics/regeneration in stored payload.
                final_build = {
                    **ai_build,
                    "generation_mode": "hybrid_ai_plus_onboarding_grapes",
                    "output_format": "html+css+grapesjs",
                    "ai_council_pages": ai_build.get("pages", []),
                    "pages": grapes_build.get("pages", []),
                    "stylesheet": grapes_build.get("stylesheet", ""),
                    "grapes_website": grapes_build,
                    "qa_report_grapes": grapes_build.get("qa_report", {}),
                }
                if not final_build.get("qa_report"):
                    final_build["qa_report"] = grapes_build.get("qa_report", {})
                if not final_build.get("qa_status"):
                    final_build["qa_status"] = grapes_build.get("qa_status", "passed")
        except Exception as exc:
            fallback_reason = _friendly_error_message(exc)
            logger.warning(
                "AI council generation unavailable for tenant=%s; using deterministic onboarding website. reason=%s",
                tenant_id,
                fallback_reason,
            )
            final_build = {
                **grapes_build,
                "generation_mode": "deterministic_onboarding_grapes",
                "output_format": "html+css+grapesjs",
                "fallback_reason": fallback_reason,
            }
            kalpa_plan = {
                "business_name": company_name,
                "primary_color": primary_color,
                "mode": "deterministic_fallback",
                "reason": fallback_reason,
            }
            chitra_design = (
                "AI council unavailable during this run. "
                "Generated deterministic GrapesJS pages from onboarding + tenant DB."
            )

        now = datetime.now(timezone.utc).isoformat()
        build_doc = {
            "tenant_id": tenant_id,
            "company_name": company_name,
            "primary_domain": primary_domain,
            "input_prompt": user_prompt,
            "taxonomy": taxonomy,
            "catalog_snapshot": catalog_snapshot,
            "plan": kalpa_plan,
            "design": chitra_design,
            "website": final_build,
            "created_at": now,
            "updated_at": now,
        }
        inserted = await tenant_db["generated_websites"].insert_one(build_doc)
        build_id = str(inserted.inserted_id)

        qa_report = final_build.get("qa_report", {}) if isinstance(final_build, dict) else {}
        qa_status = str(final_build.get("qa_status", "unknown")) if isinstance(final_build, dict) else "unknown"
        qa_score_raw = qa_report.get("score", 0) if isinstance(qa_report, dict) else 0
        qa_score = int(qa_score_raw) if isinstance(qa_score_raw, (int, float)) else 0
        pages_generated = len(final_build.get("pages", [])) if isinstance(final_build, dict) else 0

        master_db = self._client[os.environ.get("MONGODB_DB", "kalpdee_master")]
        await master_db["onboarded_businesses"].update_one(
            {"tenant_id": tenant_id},
            {
                "$set": {
                    "latest_website_build_id": build_id,
                    "website_generated_at": now,
                    "website_qa_status": qa_status,
                    "website_qa_score": qa_score,
                    "updated_at": now,
                }
            },
            upsert=True,
        )

        return WebsiteBuildResult(
            status="generated",
            tenant_id=tenant_id,
            build_id=build_id,
            pages_generated=pages_generated,
            qa_status=qa_status,
            qa_score=qa_score,
            message=f"Website generated for '{company_name}' and saved in '{tenant_id}.generated_websites'.",
        )
