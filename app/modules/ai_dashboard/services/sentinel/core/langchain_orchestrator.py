from __future__ import annotations

import json
import os
import re
from typing import Any

from langchain_openai import ChatOpenAI
from app.modules.ai_dashboard.core.config import settings


def _safe_text(value: Any) -> str:
    return str(value or "").strip()


def _contains_any(text: str, keywords: tuple[str, ...]) -> bool:
    return any(token in text for token in keywords)


def _dedupe_keep_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        key = _safe_text(item).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        ordered.append(item)
    return ordered


def _looks_like_html_document(content: str) -> bool:
    text = _safe_text(content).lower()
    return "<html" in text and "</html>" in text and ("<body" in text or "<main" in text)


def _is_single_page_requested(text: str) -> bool:
    raw = _safe_text(text).lower()
    return any(
        token in raw
        for token in (
            "single page",
            "one page",
            "landing page only",
            "one pager",
            "single-scroll",
        )
    )


class LangChainSentinelOrchestrator:
    """Sentinel prompt/code orchestrator.

    Prompt mode is optimized for copy-paste quality to other models (Qwen/Claude/etc.)
    so users get full output with styling, content, layout, and assets.
    """

    def __init__(self) -> None:
        self.openai_key = _safe_text(settings.OPENAI_API_KEY or os.getenv("OPENAI_API_KEY"))
        self.prompt_model_name = _safe_text(settings.SENTINEL_MODEL or os.getenv("SENTINEL_MODEL")) or "gpt-4o"
        self.code_model_name = (
            _safe_text(settings.SENTINEL_CODE_MODEL or os.getenv("SENTINEL_CODE_MODEL"))
            or self.prompt_model_name
        )
        self.prompt_llm = self._build_llm(model=self.prompt_model_name, temperature=0.2)
        self.code_llm = self._build_llm(model=self.code_model_name, temperature=0.15)
        self.website_styles = self._load_styles()

    def _build_llm(self, *, model: str, temperature: float) -> ChatOpenAI | None:
        if not self.openai_key:
            return None
        return ChatOpenAI(
            model=model,
            temperature=temperature,
            api_key=self.openai_key,
            max_retries=2,
        )

    def _load_styles(self) -> list[dict[str, str]]:
        return [
            {"id": "auto", "name": "Auto-Creative Director", "vibe": "Adaptive"},
            {"id": "minimalist", "name": "Minimalist", "vibe": "Clean"},
            {"id": "luxury", "name": "Luxury", "vibe": "Premium"},
            {"id": "cyberpunk", "name": "Cyberpunk", "vibe": "Futuristic"},
            {"id": "enterprise", "name": "Enterprise", "vibe": "Professional"},
        ]

    def _detect_deliverable(self, user_text: str) -> str:
        text = _safe_text(user_text).lower()
        if "final_website_generation_prompt" in text:
            return "website"
        if _contains_any(text, ("dashboard", "admin panel", "analytics panel")):
            return "dashboard"
        if _contains_any(
            text,
            (
                "website",
                "landing page",
                "web page",
                "homepage",
                "web app",
                "frontend",
                "html",
                "css",
                "ui ",
                "ux ",
            ),
        ):
            return "website"
        if _contains_any(
            text,
            (
                "database",
                "db ",
                "postgres",
                "mysql",
                "mongodb",
                "schema",
                "migration",
                "sql",
                "table",
                "collection",
            ),
        ):
            return "database_system"
        if _contains_any(text, ("api", "backend", "fastapi", "express", "endpoint", "microservice")):
            return "backend_api"
        if _contains_any(text, ("mobile app", "android", "ios", "flutter", "react native")):
            return "mobile_app"
        if _contains_any(text, ("image", "poster", "banner", "thumbnail", "logo", "visual", "artwork")):
            return "image_generation"
        if _contains_any(text, ("content", "copywriting", "blog", "ad copy", "newsletter", "campaign")):
            return "content_system"
        if _contains_any(text, ("workflow", "automation", "agent", "orchestrator")):
            return "agent_workflow"
        return "website"

    def _extract_final_website_prompt(self, user_text: str) -> str:
        text = _safe_text(user_text)
        if "FINAL_WEBSITE_GENERATION_PROMPT" not in text:
            return text

        pattern = re.compile(
            r"FINAL_WEBSITE_GENERATION_PROMPT\s*=+\s*(?P<body>[\s\S]*?)(?:\nMEDIA_LAB_PROMPTS|\nTECH_CONSTRAINTS|\nBRAND_ASSETS|$)",
            re.IGNORECASE,
        )
        match = pattern.search(text)
        if not match:
            return text
        extracted = _safe_text(match.group("body"))
        return extracted or text

    def merge_clarifications(self, user_text: str, clarifications: dict[str, str] | None = None) -> str:
        base = _safe_text(user_text)
        if not clarifications:
            return base
        rows: list[str] = []
        for key, value in clarifications.items():
            q = _safe_text(key)
            a = _safe_text(value)
            if q and a:
                rows.append(f"- {q}: {a}")
        if not rows:
            return base
        return f"{base}\n\nUser Clarifications:\n" + "\n".join(rows)

    def _normalize_pages(self, pages: list[str] | None, user_text: str) -> list[str]:
        explicit = [str(item).strip() for item in (pages or []) if str(item).strip()]
        if explicit:
            return _dedupe_keep_order(explicit)[:12]

        text = _safe_text(user_text).lower()
        inferred: list[str] = []
        catalog = (
            ("home", "Home"),
            ("about", "About"),
            ("service", "Services"),
            ("pricing", "Pricing"),
            ("product", "Products"),
            ("portfolio", "Portfolio"),
            ("project", "Projects"),
            ("faq", "FAQ"),
            ("blog", "Blog"),
            ("contact", "Contact"),
            ("dashboard", "Dashboard"),
        )
        for token, page in catalog:
            if token in text:
                inferred.append(page)
        return _dedupe_keep_order(inferred)[:12]

    def _resolve_stack_mode(self, user_text: str) -> str:
        _ = user_text
        # Sentinel Studio enforces GrapeJS-compatible output for website generation.
        return "grapejs"

    def _website_clarifying_questions(self, user_text: str, plan: dict[str, Any]) -> list[dict[str, str]]:
        text = _safe_text(user_text).lower()
        questions: list[dict[str, str]] = []
        used_ids: set[str] = set()

        must_have = plan.get("must_have") if isinstance(plan.get("must_have"), dict) else {}
        site_type = _safe_text(plan.get("site_type")).lower()

        beauty_tokens = ("salon", "makeover", "nail", "hair", "spa", "beauty", "bridal", "manicure", "pedicure")
        restaurant_tokens = ("restaurant", "cafe", "food", "menu", "dine", "dining")
        clinic_tokens = ("clinic", "doctor", "hospital", "medical", "health", "dentist")

        if _contains_any(text, beauty_tokens):
            vertical = "beauty_salon"
            vertical_label = "beauty/makeover business"
        elif _contains_any(text, restaurant_tokens):
            vertical = "restaurant"
            vertical_label = "restaurant/cafe"
        elif _contains_any(text, clinic_tokens):
            vertical = "clinic"
            vertical_label = "clinic/medical business"
        elif site_type == "ecommerce":
            vertical = "ecommerce"
            vertical_label = "ecommerce store"
        elif site_type == "saas":
            vertical = "saas"
            vertical_label = "SaaS product"
        else:
            vertical = "general"
            vertical_label = "business website"

        def add_question(
            *,
            qid: str,
            question: str,
            why: str,
            example: str = "",
            condition: bool = True,
        ) -> None:
            if not condition or qid in used_ids:
                return
            payload: dict[str, str] = {"id": qid, "question": question, "why": why}
            if example:
                payload["example"] = example
            used_ids.add(qid)
            questions.append(payload)

        add_question(
            qid="target_audience",
            question=f"Who is the exact target audience for this {vertical_label}?",
            why="Audience clarity changes copy tone, section order, and CTA language.",
            example="Example: women 20-45 in Ahmedabad looking for premium nail/hair services.",
            condition=not _contains_any(
                text,
                (
                    "b2b",
                    "b2c",
                    "students",
                    "enterprise",
                    "parents",
                    "developers",
                    "buyers",
                    "audience",
                    "women",
                    "female",
                    "male",
                    "families",
                    "brides",
                ),
            ),
        )

        add_question(
            qid="visual_style",
            question="What visual style should the brand follow (premium elegant, modern minimalist, bold luxury, etc.)?",
            why="Style direction controls typography, color palette, and layout treatment.",
            example="Example: premium elegant with warm neutral tones and gold accents.",
            condition=not _contains_any(
                text,
                ("modern", "minimal", "premium", "luxury", "bold", "playful", "corporate", "dark", "light", "elegant"),
            ),
        )

        if vertical == "beauty_salon":
            add_question(
                qid="primary_conversion_goal",
                question="What should be the primary action: WhatsApp booking, call booking, or appointment form?",
                why="This determines CTA design, sticky actions, and booking flow architecture.",
                example="Example: WhatsApp booking as primary + appointment form as secondary.",
                condition=not _contains_any(text, ("whatsapp", "appointment", "book", "call", "dm", "instagram")),
            )
            add_question(
                qid="business_location_hours",
                question="Which city/location and working hours should be shown on contact and booking sections?",
                why="Local service businesses need concrete location + schedule to convert visitors.",
                example="Example: Navrangpura, Ahmedabad | 10 AM - 8 PM (Mon-Sat).",
                condition=not _contains_any(text, ("city", "location", "address", "hours", "timing", "open", "am", "pm")),
            )
            add_question(
                qid="content_assets",
                question="Do you have real salon photos, before/after portfolio, and service price list, or should placeholders be used?",
                why="This controls realism, gallery quality, and trust-building section content.",
                example="Example: No assets yet, use premium placeholders for now.",
                condition=not _contains_any(text, ("logo", "brand", "copy", "content", "images", "assets", "photos", "portfolio")),
            )
        else:
            add_question(
                qid="primary_conversion_goal",
                question="What is the main conversion goal (lead form, booking, trial signup, direct sale, or contact)?",
                why="Primary conversion determines page priorities and section order.",
                example="Example: Lead form first, with phone call as fallback.",
                condition=not _contains_any(text, ("lead", "signup", "purchase", "book", "contact us", "conversion", "cta")),
            )
            add_question(
                qid="content_assets",
                question="Do you already have brand assets (logo, colors, real content, and images) or should placeholders be generated?",
                why="This affects output realism and whether placeholders are acceptable.",
                example="Example: No logo/content yet, generate placeholders.",
                condition=not _contains_any(text, ("logo", "brand", "copy", "content", "images", "assets")),
            )

        add_question(
            qid="pricing_rules",
            question="If pricing is included, what pricing model should be shown (plans/packages, billing cycle, trial, or contact-for-price)?",
            why="Pricing copy and package structure depend on concrete business rules.",
            example="Example: Basic/Pro/Premium packages with monthly billing.",
            condition=bool(must_have.get("pricing_page"))
            and not _contains_any(text, ("monthly", "yearly", "free trial", "plan", "starter", "pro", "enterprise", "price", "package")),
        )

        add_question(
            qid="ecommerce_policy",
            question="For ecommerce flow, which currency, payment options, and shipping policy should be used?",
            why="Checkout and cart UX cannot be finalized without commerce constraints.",
            example="Example: INR, UPI + cards + COD, shipping in 2-5 days.",
            condition=site_type == "ecommerce"
            and not _contains_any(text, ("payment", "currency", "shipping", "tax", "cod")),
        )

        return questions[:5]

    def _call_llm(self, prompt: str, *, purpose: str = "prompt") -> str:
        llm = self.code_llm if purpose == "code" else self.prompt_llm
        if not llm:
            return ""
        try:
            response = llm.invoke(prompt)
            content = getattr(response, "content", response)
            if isinstance(content, list):
                parts: list[str] = []
                for item in content:
                    if isinstance(item, dict):
                        parts.append(str(item.get("text") or ""))
                    else:
                        parts.append(str(item))
                return "\n".join(parts).strip()
            return _safe_text(content)
        except Exception:
            return ""

    def _website_visual_quality_score(self, html: str) -> int:
        text = _safe_text(html).lower()
        if not text:
            return 0
        score = 0
        checks = (
            "<style",
            "@media",
            "linear-gradient",
            "box-shadow",
            "border-radius",
            "transition",
            "<script",
            "addEventListener".lower(),
            "classList".lower(),
            "font-family",
            "section",
            "nav",
            "aria-",
        )
        for token in checks:
            if token in text:
                score += 1
        if len(text) >= 6000:
            score += 2
        elif len(text) >= 3500:
            score += 1
        return score

    def _has_multi_page_runtime(self, html: str) -> bool:
        text = _safe_text(html).lower()
        signals = (
            "hashchange",
            "data-route",
            "data-page",
            "template id=\"page-",
            "template id='page-",
            "router",
            "renderpage(",
            "window.location.hash",
            "route-",
        )
        score = sum(1 for signal in signals if signal in text)
        return score >= 2

    def _needs_multi_page(self, prompt: str) -> bool:
        text = _safe_text(prompt)
        if _is_single_page_requested(text):
            return False
        page_matches = re.findall(r"^- [A-Za-z][^:\n]*: .*Sections:", text, flags=re.MULTILINE)
        return len(page_matches) >= 2

    def _enhance_website_html(self, html: str, prompt: str, *, enforce_multi_page: bool = False) -> str:
        current_html = _safe_text(html)
        if not current_html:
            return html
        multi_page_instruction = (
            "- Implement true multi-page UX in a single HTML file using a JS router (hash/path-based) with separate page templates and route-aware rendering.\n"
            "- Do NOT keep all page content in one long scrolling page when multiple pages are required.\n"
            "- Each navbar item must switch to its dedicated page view.\n"
        ) if enforce_multi_page else ""
        quality_prompt = (
            "You are a senior frontend architect.\n"
            "Improve this website HTML into a premium, modern, highly polished design.\n"
            "Hard requirements:\n"
            "- Keep output GrapeJS-compatible HTML structure (clean editable sections/components).\n"
            "- Keep one complete HTML5 document only.\n"
            "- Improve typography, spacing, color system, gradients, shadows, cards, CTA hierarchy, and mobile responsiveness.\n"
            "- Preserve business intent, required sections, and form blocks.\n"
            "- Add high-quality micro-interactions and accessible contrast.\n"
            "- Add real JavaScript interactions (mobile nav, tabs/carousel/filter/form states) not just static HTML.\n"
            f"{multi_page_instruction}"
            "- Output code only, no explanations.\n\n"
            f"Business brief:\n{_safe_text(prompt)}\n\n"
            f"Current HTML:\n{current_html}"
        )
        improved = self._call_llm(quality_prompt, purpose="code")
        if _looks_like_html_document(improved):
            return improved
        return html

    def _extract_json_object(self, raw_text: str) -> dict[str, Any] | None:
        text = _safe_text(raw_text)
        if not text:
            return None
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

        match = re.search(r"\{[\s\S]*\}", text)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return None
        return None

    def _default_website_plan(self, user_text: str, pages: list[str] | None) -> dict[str, Any]:
        text = _safe_text(user_text).lower()

        if _contains_any(text, ("ecommerce", "store", "shop", "checkout", "cart")):
            site_type = "ecommerce"
        elif _contains_any(text, ("saas", "software", "startup", "platform", "app")):
            site_type = "saas"
        elif _contains_any(text, ("portfolio", "resume", "personal brand")):
            site_type = "portfolio"
        elif _contains_any(text, ("agency", "studio", "consulting", "service")):
            site_type = "service_business"
        elif _contains_any(text, ("restaurant", "cafe", "hotel", "travel")):
            site_type = "hospitality"
        elif _contains_any(text, ("clinic", "doctor", "medical", "health")):
            site_type = "healthcare"
        else:
            site_type = "business_website"

        page_list = self._normalize_pages(pages, user_text)
        if not page_list:
            if site_type == "ecommerce":
                page_list = ["Home", "Shop", "Product Details", "Cart", "Checkout", "FAQ", "Contact"]
            elif site_type == "saas":
                page_list = ["Home", "Features", "Pricing", "Integrations", "FAQ", "Contact"]
            elif site_type == "portfolio":
                page_list = ["Home", "About", "Projects", "Testimonials", "Contact"]
            else:
                page_list = ["Home", "About", "Services", "FAQ", "Contact"]
        else:
            lower_pages = {page.lower() for page in page_list}
            if "home" not in lower_pages:
                page_list = ["Home", *page_list]
                lower_pages = {page.lower() for page in page_list}
            if site_type == "portfolio" and not {"projects", "portfolio"}.intersection(lower_pages):
                page_list.append("Projects")
                lower_pages.add("projects")
            if site_type in {"saas", "service_business"} and "pricing" not in lower_pages:
                page_list.append("Pricing")
                lower_pages.add("pricing")
            if "contact" not in lower_pages:
                page_list.append("Contact")

        pricing_required = any(page.lower() == "pricing" for page in page_list) or site_type in {
            "saas",
            "service_business",
        }
        contact_form_required = "Contact" in page_list or site_type != "portfolio"
        blog_required = _contains_any(text, ("blog", "article", "seo", "content marketing", "news"))
        checkout_required = site_type == "ecommerce"
        booking_required = _contains_any(text, ("appointment", "booking", "book now", "schedule"))

        sections_by_page: list[dict[str, Any]] = []
        for page in page_list:
            lower = page.lower()
            if lower in ("home",):
                sections = [
                    "Hero with compelling headline + CTA",
                    "Value proposition cards",
                    "Social proof/testimonials",
                    "Primary conversion CTA strip",
                ]
            elif lower in ("pricing",):
                sections = ["Plan comparison table", "Feature matrix", "FAQ", "Final CTA"]
            elif lower in ("contact",):
                sections = [
                    "Contact form with validation",
                    "Business details (email/phone/address)",
                    "Map or service area block",
                ]
            elif lower in ("shop", "products"):
                sections = ["Filters/sort controls", "Product cards grid", "Pagination or infinite load"]
            elif lower in ("checkout",):
                sections = ["Order summary", "Billing/shipping fields", "Payment method options", "Confirmation states"]
            else:
                sections = ["Intro section", "Core content blocks", "CTA footer"]

            sections_by_page.append(
                {
                    "name": page,
                    "purpose": f"Deliver {page} information clearly and conversion-focused.",
                    "sections": sections,
                }
            )

        image_keywords = ["brand", "team", "product", "workspace"]
        if site_type == "ecommerce":
            image_keywords = ["product", "lifestyle", "studio", "detail-shot"]
        if site_type == "portfolio":
            image_keywords = ["project", "case-study", "creative", "presentation"]

        return {
            "site_type": site_type,
            "primary_goal": "Generate a complete, styled, conversion-ready website experience.",
            "audience": "general",
            "pages": sections_by_page,
            "must_have": {
                "pricing_page": pricing_required,
                "contact_form": contact_form_required,
                "blog": blog_required,
                "checkout": checkout_required,
                "booking": booking_required,
            },
            "visual_direction": "modern, polished, high-clarity layout system",
            "content_tone": "clear, confident, conversion-focused",
            "image_keywords": image_keywords,
        }

    def _llm_website_plan(self, user_text: str, base_plan: dict[str, Any]) -> dict[str, Any] | None:
        planner_prompt = (
            "You are a senior website information architect.\n"
            "Refine this website plan and return STRICT JSON only.\n"
            "No markdown, no prose.\n\n"
            "Required JSON shape:\n"
            "{\n"
            '  "site_type": "string",\n'
            '  "primary_goal": "string",\n'
            '  "audience": "string",\n'
            '  "visual_direction": "string",\n'
            '  "content_tone": "string",\n'
            '  "image_keywords": ["string"],\n'
            '  "must_have": {"pricing_page": true, "contact_form": true, "blog": false, "checkout": false, "booking": false},\n'
            '  "pages": [\n'
            '    {"name":"Home","purpose":"string","sections":["string","string"]}\n'
            "  ]\n"
            "}\n\n"
            "Rules:\n"
            "- Decide if pricing, contact form, blog, checkout, and booking are needed.\n"
            "- Keep pages practical (max 8).\n"
            "- For each page provide meaningful sections.\n"
            "- Prioritize user conversion and clarity.\n\n"
            f"User request:\n{_safe_text(user_text)}\n\n"
            f"Base plan JSON:\n{json.dumps(base_plan, ensure_ascii=True)}"
        )
        raw = self._call_llm(planner_prompt)
        parsed = self._extract_json_object(raw)
        if not parsed:
            return None
        return parsed

    def _resolve_website_plan(
        self,
        user_text: str,
        pages: list[str] | None,
        use_llm: bool = True,
    ) -> dict[str, Any]:
        base_plan = self._default_website_plan(user_text, pages)
        if not use_llm:
            return base_plan
        refined = self._llm_website_plan(user_text, base_plan)
        if not refined:
            return base_plan

        merged = dict(base_plan)
        for key in ("site_type", "primary_goal", "audience", "visual_direction", "content_tone"):
            if _safe_text(refined.get(key)):
                merged[key] = _safe_text(refined.get(key))

        image_keywords = refined.get("image_keywords")
        if isinstance(image_keywords, list):
            merged["image_keywords"] = _dedupe_keep_order([_safe_text(item) for item in image_keywords if _safe_text(item)])[:8]

        must_have = refined.get("must_have")
        if isinstance(must_have, dict):
            merged_must_have = dict(merged.get("must_have") or {})
            for field in ("pricing_page", "contact_form", "blog", "checkout", "booking"):
                if field in must_have:
                    merged_must_have[field] = bool(must_have.get(field))
            merged["must_have"] = merged_must_have

        pages_value = refined.get("pages")
        normalized_pages: list[dict[str, Any]] = []
        if isinstance(pages_value, list):
            for item in pages_value[:8]:
                if not isinstance(item, dict):
                    continue
                name = _safe_text(item.get("name"))
                if not name:
                    continue
                purpose = _safe_text(item.get("purpose")) or f"Deliver the {name} experience clearly."
                sections_raw = item.get("sections")
                sections: list[str] = []
                if isinstance(sections_raw, list):
                    sections = [str(section).strip() for section in sections_raw if str(section).strip()]
                if not sections:
                    sections = ["Intro section", "Core content", "CTA section"]
                normalized_pages.append({"name": name, "purpose": purpose, "sections": sections[:8]})

        if normalized_pages:
            merged["pages"] = normalized_pages

        return merged

    def analyze_intake(
        self,
        *,
        user_text: str,
        pages: list[str] | None = None,
        clarifications: dict[str, str] | None = None,
        fast: bool = False,
    ) -> dict[str, Any]:
        enriched_user_text = self.merge_clarifications(user_text, clarifications)
        deliverable = self._detect_deliverable(enriched_user_text)

        if deliverable in {"website", "dashboard"}:
            plan = self._resolve_website_plan(enriched_user_text, pages, use_llm=not fast)
            questions = self._website_clarifying_questions(enriched_user_text, plan)
            ready = len(questions) == 0
            confidence = max(50, 100 - (len(questions) * 12))
            return {
                "deliverable": deliverable,
                "ready_for_generation": ready,
                "confidence": confidence,
                "clarifying_questions": questions,
                "plan": plan,
                "enriched_user_text": enriched_user_text,
            }

        generic_questions: list[dict[str, str]] = []
        if not clarifications:
            generic_questions.append(
                {
                    "id": "output_depth",
                    "question": "Do you want strategic guidance only, or full implementation-ready output?",
                    "why": "Output depth changes format and completeness.",
                }
            )
        return {
            "deliverable": deliverable,
            "ready_for_generation": len(generic_questions) == 0,
            "confidence": 82 if len(generic_questions) == 0 else 68,
            "clarifying_questions": generic_questions,
            "plan": None,
            "enriched_user_text": enriched_user_text,
        }

    def _compose_website_prompt(
        self,
        *,
        user_text: str,
        style_id: str,
        colors: str | None,
        plan: dict[str, Any],
    ) -> str:
        pages = plan.get("pages") if isinstance(plan.get("pages"), list) else []
        must_have = plan.get("must_have") if isinstance(plan.get("must_have"), dict) else {}
        image_keywords = plan.get("image_keywords") if isinstance(plan.get("image_keywords"), list) else []
        color_direction = _safe_text(colors) or "auto-detect from context"
        stack_mode = self._resolve_stack_mode(user_text)

        pages_lines: list[str] = []
        for page in pages:
            if not isinstance(page, dict):
                continue
            name = _safe_text(page.get("name")) or "Page"
            purpose = _safe_text(page.get("purpose")) or "Deliver clear business value."
            sections = page.get("sections") if isinstance(page.get("sections"), list) else []
            clean_sections = [str(item).strip() for item in sections if str(item).strip()]
            sections_text = "; ".join(clean_sections[:8]) or "Intro section; Core section; CTA section"
            pages_lines.append(f"- {name}: {purpose}. Sections: {sections_text}.")
        if not pages_lines:
            pages_lines = [
                "- Home: Present value proposition, social proof, and primary CTA.",
                "- About: Explain brand story, trust, and team value.",
                "- Contact: Form + direct channels + final CTA.",
            ]

        pricing_required = bool(must_have.get("pricing_page"))
        contact_required = bool(must_have.get("contact_form"))
        blog_required = bool(must_have.get("blog"))
        checkout_required = bool(must_have.get("checkout"))
        booking_required = bool(must_have.get("booking"))
        enforce_multi_page = not _is_single_page_requested(user_text)

        images_hint = ", ".join([str(item).strip() for item in image_keywords if str(item).strip()][:8]) or "brand, product, workspace"
        if stack_mode == "grapejs":
            stack_instruction = (
                "Generate GrapeJS-compatible HTML structure (clean editable sections/components with data-gjs-friendly markup). "
                "You may use any CSS approach to maximize visual quality: custom CSS, CSS variables, Bootstrap 5, utility classes, and animation libraries if CDN-friendly. "
                "Keep final output as one runnable HTML5 document with embedded or linked CSS/JS that works directly in browser preview."
            )
        else:
            stack_instruction = (
                "Generate GrapeJS-compatible HTML structure (clean editable sections/components with data-gjs-friendly markup). "
                "You may use any CSS approach to maximize visual quality: custom CSS, CSS variables, Bootstrap 5, utility classes, and animation libraries if CDN-friendly. "
                "Keep final output as one runnable HTML5 document with embedded or linked CSS/JS that works directly in browser preview."
            )

        return (
            "You are a principal web product engineer, UI/UX designer, and conversion copywriter.\n"
            "Your task is to build a complete production-grade website from this brief.\n"
            "Do not return a summary. Return working implementation output.\n\n"
            f"PROJECT REQUEST:\n{_safe_text(user_text)}\n\n"
            "AUTOMATIC STRATEGY DECISIONS (already finalized):\n"
            f"- site_type: {_safe_text(plan.get('site_type')) or 'website'}\n"
            f"- goal: {_safe_text(plan.get('primary_goal')) or 'business growth'}\n"
            f"- audience: {_safe_text(plan.get('audience')) or 'general audience'}\n"
            f"- style_direction: {_safe_text(style_id) or 'auto'}\n"
            f"- visual_direction: {_safe_text(plan.get('visual_direction')) or 'modern premium'}\n"
            f"- tone: {_safe_text(plan.get('content_tone')) or 'confident and clear'}\n"
            f"- color_direction: {color_direction}\n"
            f"- include_pricing_page: {'yes' if pricing_required else 'no'}\n"
            f"- include_contact_form: {'yes' if contact_required else 'no'}\n"
            f"- include_blog: {'yes' if blog_required else 'no'}\n"
            f"- include_checkout: {'yes' if checkout_required else 'no'}\n"
            f"- include_booking: {'yes' if booking_required else 'no'}\n\n"
            "PAGE PLAN (must follow):\n"
            f"{chr(10).join(pages_lines)}\n\n"
            "NON-NEGOTIABLE BUILD RULES:\n"
            "1. Create a visually rich, fully styled interface with modern spacing, hierarchy, and component design.\n"
            "2. Use real, contextual copywriting for headings, subheadings, benefits, CTAs, and microcopy.\n"
            "3. Include real image URLs (Unsplash/LoremFlickr allowed) based on keywords: "
            f"{images_hint}.\n"
            "4. Implement responsive behavior for mobile, tablet, and desktop.\n"
            "5. Use a coherent design token system (colors, spacing, typography, radius, shadows).\n"
            "6. Provide interactive states: hover/focus/active; smooth motion where meaningful.\n"
            "7. If contact form is enabled, include validation rules + success/error UI states.\n"
            "8. If pricing page is enabled, include clear tier comparison + CTA per tier.\n"
            "9. If checkout is enabled, include cart summary, billing form, and payment-state UX blocks.\n"
            "10. Add SEO basics: title, description, semantic landmarks, and alt text strategy.\n"
            "11. Accessibility baseline: contrast-safe palette, keyboard-friendly controls, readable typography.\n"
            "12. Performance baseline: optimized layout, minimal blocking resources, efficient media usage.\n\n"
            "13. Add JavaScript-powered interactions (nav behavior, dynamic cards or filters, form validation, UI state changes).\n"
            f"14. {'Implement multi-page UX with JS routing and separate views per page from PAGE PLAN.' if enforce_multi_page else 'Single-page layout is acceptable for this request.'}\n\n"
            "STACK / TECH CONSTRAINT:\n"
            f"- {stack_instruction}\n"
            "- The final output must be valid HTML5 document structure.\n\n"
            "OUTPUT FORMAT (strict):\n"
            "- Return one complete HTML5 file with embedded CSS and JS.\n"
            "- Output code/content only. No explanations.\n\n"
            "FINAL SELF-CHECK BEFORE RETURN:\n"
            "- Is there complete styling (not plain text)?\n"
            "- Is there real content (not placeholders)?\n"
            "- Are required pages/features implemented?\n"
            f"- {'Are pages separated through route/view switching (not one long scroll)?' if enforce_multi_page else 'Is single-page flow clean and complete?'}\n"
            "- Does layout look complete in a web preview?\n\n"
            "Now generate the final website implementation."
        )

    def _compose_database_prompt(self, user_text: str) -> str:
        return (
            "You are a senior data architect and backend engineer.\n"
            "Build a production-grade database design and implementation blueprint.\n\n"
            f"Business request:\n{_safe_text(user_text)}\n\n"
            "Return:\n"
            "1) Data model decisions and rationale\n"
            "2) Full schema (tables/collections, keys, constraints)\n"
            "3) Index strategy + expected query patterns\n"
            "4) Migration plan with rollback notes\n"
            "5) Seed data examples\n"
            "6) Security + backup/retention approach\n"
            "7) Validation checklist\n"
            "Keep output executable and specific."
        )

    def _compose_generic_prompt(self, user_text: str, deliverable: str) -> str:
        return (
            "You are a senior prompt engineer.\n"
            "Create one execution-grade prompt for the requested deliverable.\n"
            "The prompt must force complete output quality, not summaries.\n\n"
            f"Deliverable type: {deliverable}\n"
            f"User request: {_safe_text(user_text)}\n\n"
            "Include role, objective, assumptions, constraints, execution steps, output format, "
            "and strict quality checks."
        )

    def scan_website_options(self, user_text: str, reference_image_buffer: Any = None) -> dict[str, Any]:
        deliverable = self._detect_deliverable(user_text)
        if deliverable == "image_generation":
            styles = [{"id": "image-director", "name": "Visual Prompt Director", "vibe": "Creative"}]
            mode = "design"
        else:
            styles = self.website_styles
            mode = "website"

        return {
            "mode": mode,
            "detected_colors": "Auto-Detect",
            "available_styles": styles,
            "detected_deliverable": deliverable,
        }

    def render_final_prompt(
        self,
        user_text: str,
        style_id: str,
        pages: list[str] | None = None,
        colors: str | None = None,
        fast: bool = False,
    ) -> str:
        direct_prompt = self._extract_final_website_prompt(user_text)
        if direct_prompt and direct_prompt != _safe_text(user_text):
            return direct_prompt

        deliverable = self._detect_deliverable(direct_prompt)
        if deliverable in {"website", "dashboard"}:
            plan = self._resolve_website_plan(direct_prompt, pages, use_llm=not fast)
            return self._compose_website_prompt(
                user_text=direct_prompt,
                style_id=style_id,
                colors=colors,
                plan=plan,
            )
        if deliverable == "database_system":
            return self._compose_database_prompt(direct_prompt)
        return self._compose_generic_prompt(direct_prompt, deliverable)

    def render_code(
        self,
        user_text: str,
        style_id: str | None = None,
        pages: list[str] | None = None,
        colors: str | None = None,
        prebuilt_prompt: str | None = None,
    ) -> str:
        """Code mode asks the selected LLM to execute the generated prompt."""
        input_text = _safe_text(user_text)
        prepared = _safe_text(prebuilt_prompt)
        if prepared:
            prompt = prepared
        else:
            direct_prompt = self._extract_final_website_prompt(input_text)
            prompt = (
                direct_prompt
                if direct_prompt and direct_prompt != input_text
                else self.render_final_prompt(
                    user_text=input_text,
                    style_id=_safe_text(style_id) or "auto",
                    pages=pages,
                    colors=colors,
                )
            )
        deliverable = self._detect_deliverable(prompt)
        if deliverable in {"website", "dashboard"}:
            final_instruction = (
                "Build a complete website and return ONLY one full HTML5 document.\n"
                "Strict rules:\n"
                "- Begin with <!DOCTYPE html>\n"
                "- Include <html>, <head>, and <body>\n"
                "- Include complete CSS and JS within the document\n"
                "- Do not return explanations, markdown, bullet points, or prompt text\n\n"
                f"{prompt}"
            )
        else:
            final_instruction = (
                "Execute the following instruction and return implementation output only:\n\n"
                f"{prompt}"
            )
        generated = self._call_llm(final_instruction, purpose="code")
        if deliverable in {"website", "dashboard"}:
            if _looks_like_html_document(generated):
                needs_multi_page = self._needs_multi_page(prompt)
                weak_visual = self._website_visual_quality_score(generated) < 7
                weak_structure = needs_multi_page and not self._has_multi_page_runtime(generated)
                if weak_visual or weak_structure:
                    return self._enhance_website_html(
                        generated,
                        prompt,
                        enforce_multi_page=needs_multi_page,
                    )
                return generated
            recovery_instruction = (
                "Your previous response was not valid HTML.\n"
                "Regenerate and return ONLY one complete HTML5 document.\n"
                "No markdown and no commentary.\n\n"
                f"{prompt}"
            )
            recovered = self._call_llm(recovery_instruction, purpose="code")
            if _looks_like_html_document(recovered):
                needs_multi_page = self._needs_multi_page(prompt)
                weak_visual = self._website_visual_quality_score(recovered) < 7
                weak_structure = needs_multi_page and not self._has_multi_page_runtime(recovered)
                if weak_visual or weak_structure:
                    return self._enhance_website_html(
                        recovered,
                        prompt,
                        enforce_multi_page=needs_multi_page,
                    )
                return recovered

            safe_text = _safe_text(recovered) or _safe_text(generated) or _safe_text(prompt)
            escaped = (
                safe_text.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            return (
                "<!DOCTYPE html><html><head><meta charset='UTF-8' />"
                "<meta name='viewport' content='width=device-width, initial-scale=1.0' />"
                "<style>body{margin:0;padding:24px;background:#0a1020;color:#d8e5ff;"
                "font-family:Inter,Arial,sans-serif;}pre{white-space:pre-wrap;"
                "font-family:ui-monospace,SFMono-Regular,Menlo,monospace;line-height:1.4;}"
                "</style></head><body><h2>Website generation fallback</h2>"
                "<p>Model did not return valid HTML. Showing raw output for debugging.</p>"
                f"<pre>{escaped}</pre></body></html>"
            )
        if generated:
            return generated
        return prompt
