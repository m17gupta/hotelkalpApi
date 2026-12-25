import re
import urllib.parse
import random
import logging
from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate
from langchain_chroma import Chroma
from langchain_openai import OpenAIEmbeddings
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel, Field
from typing import List, Optional

logger = logging.getLogger(__name__)

# ============================================================
# 1. SCHEMA - BLOCK BASED
# ============================================================
class BlockSchema(BaseModel):
    id: str = Field(description="Unique block ID, e.g., 'hero-section'")
    label: str = Field(description="Human readable label, e.g., 'Hero'")
    category: str = Field(description="Category, e.g., 'Header', 'Features', 'Content', 'Footer'")
    content: str = Field(description="Full HTML content of the block using Tailwind CSS classes")

class PageStructure(BaseModel):
    slug: str = Field(description="The URL path e.g. 'home', 'about', 'services'")
    title: str = Field(description="Page title displayed in navigation")
    blocks: List[BlockSchema] = Field(description="List of HTML blocks that compose the page")

class WebsiteSchema(BaseModel):
    business_name: str = Field(description="Business name")
    theme_color: str = Field(description="Primary hex color e.g. #6366f1")
    pages: List[PageStructure] = Field(description="Complete list of all pages")

# ============================================================
# 2. SETUP — lazy initialization so import doesn't crash
# ============================================================
_embedding_fn = None
_llm = None
_llm_creative = None
_db = None

def get_embedding_fn():
    global _embedding_fn
    if _embedding_fn is None:
        _embedding_fn = OpenAIEmbeddings(model="text-embedding-3-large")
    return _embedding_fn

def get_llm():
    global _llm
    if _llm is None:
        _llm = ChatOpenAI(model="gpt-4o", temperature=0.3)
    return _llm

def get_llm_creative():
    global _llm_creative
    if _llm_creative is None:
        _llm_creative = ChatOpenAI(model="gpt-4o", temperature=0.5)
    return _llm_creative

def get_db():
    global _db
    if _db is None:
        _db = Chroma(persist_directory="./data/team_brain", embedding_function=get_embedding_fn())
    return _db

# Backwards-compatible aliases used later in the file
embedding_fn = property(get_embedding_fn)
llm = property(get_llm)
llm_creative = property(get_llm_creative)
db = property(get_db)

def get_agent_knowledge(agent_name, query, k=5):
    """
    Retrieve agent-specific context from Chroma.

    Fail-safe behavior:
    If vector retrieval fails (e.g., corrupted index / missing id), return empty
    knowledge so generation pipeline can continue instead of crashing.
    """
    try:
        results = get_db().similarity_search(query, k=k, filter={"agent": agent_name})
        return "\n".join([doc.page_content for doc in results])
    except Exception as exc:
        logger.warning(
            "Agent knowledge lookup failed for agent=%s; continuing without retrieval context: %s",
            agent_name,
            exc,
        )
        return ""

# ============================================================
# 3. KALPA — BUSINESS ANALYST
# ============================================================
async def kalpa_brain(user_input):
    knowledge = get_agent_knowledge("kalpa", user_input)
    
    prompt = ChatPromptTemplate.from_template("""
    You are **Kalpa**, an elite Business Analyst AI with deep knowledge of 40+ industries.
    
    YOUR KNOWLEDGE BASE:
    {knowledge}

    USER REQUEST:
    {input}

    YOUR TASK — Perform a comprehensive business analysis:

    1. **Identify the Industry** — Classify the business into the correct industry (Automotive, Beauty, Construction, E-commerce, Education, Finance, Fitness, Food, Gaming, Healthcare, Hospitality, Interior Design, Legal, Manufacturing, Non-Profit, Photography, Real Estate, Restaurant, SaaS, Travel, Wedding, Wellness, etc.)

    2. **Extract Business Details** — Pull out the business name, primary color (if mentioned), and any specific requirements from the user input.

    3. **Recommend ALL Pages** — Based on the industry, recommend a COMPLETE set of pages. Every website MUST have: Home, About, Contact. Then add industry-specific pages. If the user specifies pages, use ALL of them.

    4. **Detect Features & Modules** — Identify which features the business needs.
       IMPORTANT: If any of these keywords appear in the user input OR are standard for the industry, you MUST include the corresponding module:
       - "booking", "reservation", "appointment", "schedule" → module: "booking"
       - "room", "hotel", "stay", "check-in" → modules: "booking", "calendar", "room_cards"
       - "restaurant", "table", "dining" → modules: "table_reservation", "menu"
       - "salon", "spa", "clinic", "consultation" → modules: "appointment_booking", "calendar"
       - "shop", "store", "buy", "cart", "e-commerce" → modules: "product_grid", "shopping_cart", "checkout"
       - "gallery", "portfolio", "photos" → module: "gallery"
       - "menu", "food", "dishes" → module: "menu_tabs"
       - "pricing", "plans" → module: "pricing_table"
       - "blog", "articles" → module: "blog_grid"
       - "calendar", "events", "schedule" → module: "calendar"
       - "testimonials", "reviews" → module: "testimonial_slider"
       - "FAQ", "questions" → module: "faq_accordion"
       
       For Hotels: ALWAYS include → booking, room_cards, calendar, gallery, testimonial_slider
       For Restaurants: ALWAYS include → table_reservation, menu_tabs, gallery
       For Salons/Spas: ALWAYS include → appointment_booking, calendar, service_cards
       For E-commerce: ALWAYS include → product_grid, shopping_cart, checkout, filters
       For Healthcare: ALWAYS include → appointment_booking, calendar, doctor_cards

    5. **Extract Dynamic Attributes** — What data fields are relevant for this business's core items?

    6. **Branding** — If no color is specified, recommend the BEST color for this industry per your knowledge base.

    CRITICAL RULES:
    - If user mentions specific pages, include ALL of them
    - If user mentions specific features, include ALL of them
    - Generate realistic, industry-appropriate content
    - The recommended_pages list should have 5-8 pages minimum
    - ALWAYS detect and include booking/reservation/cart modules appropriate for the industry

    OUTPUT — Return ONLY valid JSON in this exact format:
    {{
      "business_name": "The Name",
      "primary_color": "#hexcode",
      "industry": "Industry Name",
      "business_model": "Service | Product | Subscription | Hybrid",
      "core_item_name": "Room | Dish | Property | Product | Service",
      "dynamic_attributes": ["attr1", "attr2", "attr3", "attr4", "attr5"],
      "recommended_pages": ["Home", "Page2", "Page3", "Page4", "Page5", "About", "Contact"],
      "active_modules": ["module1", "module2", "module3"],
      "target_audience": "Brief description of target customers",
      "brand_vibe": "2-3 words describing the brand feel"
    }}
    """)
    chain = prompt | get_llm() | JsonOutputParser()
    return await chain.ainvoke({"input": user_input, "knowledge": knowledge})

# ============================================================
# 4. CHITRA — DESIGN SPECIALIST
# ============================================================
async def chitra_brain(kalpa_json_str):
    knowledge = get_agent_knowledge("chitra", kalpa_json_str)
    
    prompt = ChatPromptTemplate.from_template("""
    You are **Chitra**, a world-class UI/UX Designer who creates stunning visual identities.
    
    YOUR DESIGN KNOWLEDGE:
    {knowledge}

    BUSINESS PLAN FROM KALPA:
    {plan}

    YOUR TASK — Create a COMPREHENSIVE Style Guide that Veda (the coder) will use to build the website.

    Generate a detailed style guide covering:

    ## 1. COLOR SYSTEM
    - **Primary Color:** Use the hex from the plan (or pick the perfect one for this industry)
    - **Primary Dark:** A darker shade for hover states
    - **Primary Light:** A lighter tint for backgrounds
    - **Accent Color:** A complementary color for CTAs and highlights
    - **Neutral Palette:** bg colors for sections (white, gray-50, gray-900 for dark sections)

    ## 2. TYPOGRAPHY
    - **Heading Font:** Pick the PERFECT Google Font for this industry (e.g., "Playfair Display" for luxury, "Inter" for tech, "Fredoka One" for playful)
    - **Body Font:** A complementary readable font
    - **Size System:** Hero: text-5xl md:text-6xl, Section: text-3xl md:text-4xl, Body: text-base md:text-lg

    ## 3. COMPONENT STYLES (Tailwind Classes)
    Give EXACT Tailwind classes for:
    - **Hero Section:** Full-width hero with overlay, CTA buttons
    - **Section Container:** max-w-7xl mx-auto px-4 sm:px-6 lg:px-8
    - **Cards:** Rounded corners, shadows, hover effects
    - **Buttons Primary:** bg-[#hex] text-white px-8 py-4 rounded-xl font-semibold hover:opacity-90 transition
    - **Buttons Secondary:** Border variant
    - **Navigation:** Sticky nav with glass effect or solid background
    - **Footer:** Dark or branded footer

    ## 4. DESIGN PRINCIPLES FOR THIS BUSINESS
    - What mood should the website convey?
    - What visual elements are appropriate? (gradients, textures, parallax, etc.)
    - What imagery style should Maya (the image AI) generate?
    - Special industry-specific patterns (e.g., menu layout for restaurants, room cards for hotels)

    ## 5. PAGE-SPECIFIC DESIGN NOTES
    For EACH page in the plan, describe what blocks/sections it should contain and the visual treatment.

    Be EXTREMELY specific with Tailwind classes. Veda will copy these directly into code.
    """)
    chain = prompt | get_llm_creative()
    return await chain.ainvoke({"plan": kalpa_json_str, "knowledge": knowledge})

# ============================================================
# 5. VEDA — SENIOR ARCHITECT (Code Generator)
# ============================================================
# ============================================================
# 5. VEDA — SENIOR ARCHITECT (Code Generator)
# ============================================================
async def veda_brain(design_specs):
    knowledge = get_agent_knowledge("veda", "advanced components booking systems calendar appointment reservation room cards hotel restaurant checkout cart shopping ecommerce tabs accordion carousel modal interactive slider testimonials pricing gallery FAQ team hero grapesjs data-gjs theme dark mode", k=10)
    parser = JsonOutputParser(pydantic_object=WebsiteSchema)

    prompt = ChatPromptTemplate.from_template("""
    You are **Veda**, a Senior Frontend Architect who writes beautiful, production-ready HTML with Tailwind CSS.
    Your code quality rivals the best websites on the internet.

    YOUR COMPONENT LIBRARY:
    {knowledge}

    DESIGN SPECIFICATIONS FROM CHITRA:
    {specs}

    YOUR TASK — Generate a COMPLETE, MULTI-PAGE website compatible with GrapesJS.

    ═══════════════════════════════════════════════════
    CRITICAL RULES — READ CAREFULLY
    ═══════════════════════════════════════════════════

    1. **GENERATE ALL PAGES** — You MUST generate EVERY page mentioned in the design specs.
       Each page must have 4-8 blocks. DO NOT skip any page. DO NOT generate only 1 page.

    2. **BLOCK ARCHITECTURE** — Each page should have these block types:
       - **Hero/Header Block:** Full-width hero with compelling headline, subtext, and CTA
       - **Content Blocks:** 2-4 content sections (features, services, about, etc.)
       - **Social Proof:** Testimonials, stats, or trust badges
       - **CTA Block:** Call-to-action section before footer
       - **Footer Block:** Complete footer with links, contact info, social icons

    3. **HTML QUALITY — Enterprise Grade:**
       - Use semantic HTML5: <header>, <main>, <section>, <article>, <footer>
       - Every section: `<section class="py-16 md:py-24 bg-...">`
       - Container: `<div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">`
       - Headings: `text-3xl md:text-4xl lg:text-5xl font-bold text-gray-900`
       - Body text: `text-base md:text-lg text-gray-600 leading-relaxed`
       - Cards: `bg-white rounded-2xl shadow-lg border border-gray-100 overflow-hidden hover:shadow-xl transition-all duration-300`
       - Buttons: `bg-[#PRIMARY] text-white px-8 py-4 rounded-xl font-semibold hover:opacity-90 transition-all duration-300`
       - Grids: `grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-8`

    4. **DESIGN EXCELLENCE:**
       - Use the PRIMARY COLOR from design specs with bg-[#hex] and text-[#hex]
       - Alternate section backgrounds: white → gray-50 → white → dark
       - Include hover transitions on all interactive elements
       - Use proper spacing: py-16 md:py-24 for sections, mb-12 for headings
       - Use `group` and `group-hover:` for card hover effects
       - Add `aspect-video` or `aspect-square` for image containers
       - Use gradient overlays on hero images: `bg-gradient-to-r from-black/70 to-black/30`

    5. **IMAGE PROTOCOL (MAYA) — STRICT:**
       - Format: src="MAYA: clear descriptive image prompt"
       - Make descriptions SPECIFIC to the business and industry
       - NEVER use quotes inside the description
       - GOOD: src="MAYA: A modern luxury hotel lobby with marble floors and warm ambient lighting"
       - GOOD: src="MAYA: Fresh Italian pasta dish with basil garnish on a white plate"
       - BAD: src="MAYA: image" or src="MAYA: photo"
       - Use 3-5 MAYA images per page

    6. **REALISTIC CONTENT:**
       - Write REAL, compelling copy (not "Lorem ipsum")
       - Use industry-appropriate headlines
       - Include realistic prices, phone numbers, addresses
       - Write persuasive CTAs
       - Include proper navigation links between pages

    7. **PAGE-SPECIFIC REQUIREMENTS:**
       - HOME: Hero + Features/Services + Stats + Testimonials + CTA + Footer (6-8 blocks)
       - ABOUT: Story + Mission/Values + Team + Stats + Footer
       - SERVICES: Service Grid + Individual Service Details + CTA
       - CONTACT: Contact Form + Map/Location + Business Hours
       - GALLERY: Photo Grid (3-4 columns) with image carousel
       - MENU: Category tabs (with JS tab switching) with items, descriptions, and prices
       - PRICING: 3-tier pricing table with popular badge
       - PORTFOLIO: Project showcase with category filters
       - BOOKING: COMPLETE booking form with date picker, time slots, service selection, guest info, and confirmation summary. NOT just a basic contact form.
       - ROOMS: Room cards showing photo, amenities icons, price per night, and Book Now button
       - SHOP/PRODUCTS: Product grid with filters sidebar, product cards with Add to Cart, and shopping cart component
       - CHECKOUT: Full checkout form with shipping info, payment method, and order summary
       - BLOG: Article cards grid
       - TEAM: Team member cards with photos and roles
       - FAQ: Expandable accordion with toggle functionality

    8. **INTERACTIVE COMPONENTS (CRITICAL):**
       When the design requires interactive functionality, you MUST include working JavaScript:
       - **Tabs:** Use onclick handlers with switchTab() function to show/hide tab panels
       - **Accordion/FAQ:** Use onclick toggleAccordion() to expand/collapse sections
       - **Image Carousel:** Use moveCarousel() with translateX for sliding images
       - **Modal/Popup:** Use openModal()/closeModal() for booking popups
       - **Mobile Menu:** Use toggleMobileMenu() for hamburger navigation
       - **Date Pickers:** Use <input type="date"> and time slot buttons
       - Include the <script> tag at the END of the block content for these components.
       - Keep JS minimal and vanilla (no libraries).

    9. **BOOKING & RESERVATION RULES (CRITICAL):**
       If a "booking", "reservation", or "appointment" module is active:
       - Hotel: Include a booking search bar (check-in, check-out, guests, room type, search button)
       - Restaurant: Include table reservation form (date, time, party size, occasion, contact)
       - Salon/Spa: Include multi-step appointment form (service → date/time → confirmation)
       - Healthcare: Include appointment form (department, doctor, date, time, patient info)
       - Any service: Include at minimum a date picker, time slots, and contact fields
       - NEVER just put a "Contact Us" form when booking is needed

    10. **E-COMMERCE RULES:**
       If a "product_grid", "shopping_cart", or "checkout" module is active:
       - Product cards must have: image, name, price, rating stars, Add to Cart button, wishlist heart
       - Include a filter sidebar (category checkboxes, price range slider, color swatches)
       - Shopping cart: item list with quantity +/- buttons, subtotal, shipping, total
       - Checkout: shipping form + payment method + order summary sidebar

    11. **GRAPESJS COMPATIBILITY (IMPORTANT):**
       - Add `data-gjs-type` attributes to key elements: "text", "image", "link", "video", "map", "input".
       - Add `data-gjs-name` to structural elements (Sections, Grids, Cards) for easy layer navigation.
       - Example: `<section data-gjs-name="Hero Section" class="...">` 
       - Example: `<h1 data-gjs-type="text">Title</h1>`
       - Example: `<img data-gjs-type="image" src="MAYA:..." />`
       - **DO NOT** use inline styles.

    {format_instructions}
    """)
    
    chain = prompt | get_llm() | parser
    return await chain.ainvoke({
        "specs": design_specs, 
        "knowledge": knowledge,
        "format_instructions": parser.get_format_instructions()
    })

# ============================================================
# 6. MAYA — VISUAL ARTIST (Image Generation)
# ============================================================
async def maya_brain(website_json: dict):
    knowledge = get_agent_knowledge("maya", "image prompt engineering professional photography")
    print("🎨 Maya is painting blocks...")
    if not website_json.get('pages'): return website_json

    for page in website_json.get('pages', []):
        blocks = page.get('blocks', [])
        for block in blocks:
            html = block.get('content', '')
            
            def generate_url(desc):
                clean_desc = desc.replace('"', '').replace("'", "").strip()
                # Enhance the prompt with professional photography keywords
                if len(clean_desc) < 30:
                    clean_desc = f"Professional high quality photo of {clean_desc}, editorial photography, high resolution"
                print(f"   👉 Image for: {clean_desc[:60]}")
                
                safe_desc = urllib.parse.quote(clean_desc)
                seed = random.randint(1, 9999)
                return f"https://image.pollinations.ai/prompt/{safe_desc}?width=800&height=600&nologo=true&seed={seed}"

            # Robust Regex for MAYA tags (handles spaces and both quote types)
            html = re.sub(
                r'src\s*=\s*"MAYA\s*:\s*([^"]+)"', 
                lambda m: f'src="{generate_url(m.group(1))}"', 
                html, 
                flags=re.IGNORECASE
            )
            html = re.sub(
                r"src\s*=\s*'MAYA\s*:\s*([^']+)'", 
                lambda m: f"src='{generate_url(m.group(1))}'", 
                html,
                flags=re.IGNORECASE
            )
            
            block["content"] = html
            
    return website_json

# ============================================================
# 7. DRISHTI — QA ENGINEER
# ============================================================
async def drishti_brain(website_json: dict):
    """Performs automated QA checks on the generated website."""
    issues = []
    total_blocks = 0
    total_pages = len(website_json.get('pages', []))
    
    for page in website_json.get('pages', []):
        blocks = page.get('blocks', [])
        total_blocks += len(blocks)
        
        for block in blocks:
            html = block.get('content', '')
            
            # Check 1: Empty blocks
            if not html or len(html.strip()) < 10:
                issues.append(f"Empty block '{block.get('id')}' on page '{page.get('slug')}'")
            
            # Check 2: Unresolved MAYA tags
            if 'MAYA:' in html:
                issues.append(f"Unresolved MAYA tag in '{block.get('id')}' on '{page.get('slug')}'")
            
            # Check 3: Missing alt attributes on images
            img_tags = re.findall(r'<img[^>]*>', html)
            for img in img_tags:
                if 'alt=' not in img:
                    issues.append(f"Missing alt attribute on image in '{block.get('id')}'")
            
            # Check 4: Broken Tailwind classes (common mistakes)
            if 'class=""' in html:
                issues.append(f"Empty class attribute in '{block.get('id')}'")
                
            # Check 5: GrapesJS Compatibility
            if 'data-gjs-' not in html:
                issues.append(f"Missing GrapesJS attributes in '{block.get('id')}' - low editability")
    
    # Build QA report
    website_json["qa_status"] = "passed" if len(issues) == 0 else "issues_found"
    website_json["qa_report"] = {
        "total_pages": total_pages,
        "total_blocks": total_blocks,
        "issues_count": len(issues),
        "issues": issues[:10],  # Cap at 10
        "score": max(0, 100 - (len(issues) * 5))
    }
    
    print(f"🕵️ Drishti QA: {total_pages} pages, {total_blocks} blocks, {len(issues)} issues, score: {website_json['qa_report']['score']}/100")
    return website_json
