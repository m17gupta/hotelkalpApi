from jinja2 import Environment, FileSystemLoader
from .intent_parser import IntentParser
from .guardrails import GuardrailInjector
from .vision_helpers import classify_image_context, detect_all_items, extract_color_palette, client, analyze_style_context
from .scraper import scrape_website_context
import random
import re
import copy

class SentinelOrchestrator:
    def __init__(self, template_dir="templates"):
        self.parser = IntentParser()
        self.guard = GuardrailInjector()
        self.env = Environment(loader=FileSystemLoader(template_dir))
        
        # --- PALETTE LIBRARY ---
        self.palette_library = {
            "default": { "light": {"bg": "#ffffff", "text": "#1e293b", "accent": "#3b82f6", "card": "#f8fafc"} },
            "minimalist": { "light": {"bg": "#ffffff", "text": "#111111", "accent": "#000000", "card": "#f3f3f3"} },
            "cyberpunk": { "light": {"bg": "#020617", "text": "#e2e8f0", "accent": "#d946ef", "card": "#1e293b"} },
            "luxury": { "light": {"bg": "#0c0a09", "text": "#e7e5e4", "accent": "#fbbf24", "card": "#1c1917"} },
            "forest": { "light": {"bg": "#f0fdf4", "text": "#052e16", "accent": "#16a34a", "card": "#ffffff"} },
            "sunset": { "light": {"bg": "#fff7ed", "text": "#431407", "accent": "#f97316", "card": "#ffffff"} }
        }
        
        # --- STYLE LIBRARY ---
        self.website_styles = [
            {"id": "minimalist", "name": "SaaS Minimalist", "style": "Clean Modern", "layout": "Grid", "vibe": "Tech", "nav_style": "Glass", "animation": "Fade", "default_colors": "minimalist"},
            {"id": "creators_lane", "name": "Creators Bento", "style": "Bento Grid", "layout": "Grid", "vibe": "Bold", "nav_style": "Pill", "animation": "Scale", "default_colors": "cyberpunk"},
            {"id": "luxury", "name": "Dark Luxury", "style": "Cinematic", "layout": "Full", "vibe": "Exclusive", "nav_style": "Minimal", "animation": "Zoom", "default_colors": "luxury"},
            {"id": "neobrutalism", "name": "Neo-Brutalist", "style": "Brutalist", "layout": "Asym", "vibe": "Retro", "nav_style": "Sticky", "animation": "Marquee", "default_colors": "minimalist"},
            {"id": "cyberpunk", "name": "Cyberpunk Glass", "style": "Futuristic", "layout": "Floating", "vibe": "Neon", "nav_style": "Dock", "animation": "Glitch", "default_colors": "cyberpunk"}
        ]

    def _detect_intent(self, user_text):
        text = user_text.lower()
        design_keywords = ["sofa", "chair", "kitchen", "room", "living", "bedroom", "exterior", "garden", "change", "replace", "add"]
        # If URL present, it's a website task
        if "http" in text: return "website_build"
        
        design_score = sum(1 for k in design_keywords if k in text)
        return "design_edit" if design_score > 0 else "website_build"

    def _get_smart_palette(self, user_text, style_id):
        # (Same helper as before)
        text = user_text.lower()
        if "green" in text: return self.palette_library["forest"]
        if "purple" in text: return self.palette_library["cyberpunk"]
        if "gold" in text: return self.palette_library["luxury"]
        style = next((s for s in self.website_styles if s["id"] == style_id), self.website_styles[0])
        key = style.get("default_colors", "default")
        return self.palette_library.get(key, self.palette_library["default"])

    # --- PHASE 1: SCAN ---
    def scan_website_options(self, user_text: str, reference_image_buffer=None):
        intent = self._detect_intent(user_text)
        detected_colors = []
        visual_style_desc = ""

        # 1. URL Scraping
        url_match = re.search(r'(https?://[^\s]+)', user_text)
        if url_match:
            print(f"🔗 Scanning URL: {url_match.group(0)}")
            scrape_data = scrape_website_context(url_match.group(0))
            if scrape_data['colors']: detected_colors.extend(scrape_data['colors'])
            # We don't need to return the text summary here, render_code will grab it fresh.

        # 2. Vision Analysis
        if reference_image_buffer:
            img_colors = extract_color_palette(reference_image_buffer)
            if img_colors and img_colors != "auto": detected_colors.append(img_colors)
            try:
                visual_style_desc = analyze_style_context(reference_image_buffer)
            except:
                visual_style_desc = "Modern Style"

        # 3. Hex Codes
        hex_codes = re.findall(r'#(?:[0-9a-fA-F]{3}){1,2}\b', user_text)
        if hex_codes: detected_colors.extend(hex_codes)

        final_palette = ", ".join(list(set(detected_colors))) if detected_colors else "auto"

        if intent == "design_edit":
            return {
                "mode": "design_edit",
                "detected_colors": final_palette,
                "detected_style": visual_style_desc,
                "available_styles": [{"id": "midjourney", "name": "AI Image Generator", "vibe": "Photorealistic"}]
            }
        else:
            return {
                "mode": "website",
                "detected_colors": final_palette,
                "available_styles": self.website_styles 
            }

    # --- PHASE 2A: GENERATE IMAGE PROMPT ---
    def render_final_prompt(self, user_text, style_id, colors):
        intent = self._detect_intent(user_text)
        
        if intent == "design_edit":
            template = self.env.get_template("design_edit_v1.j2")
            prompt_instructions = template.render(visual_style="Modern Style", user_text=user_text)
            try:
                response = client.chat.completions.create(
                    model="gpt-4o",
                    messages=[{"role": "system", "content": "You are an expert Midjourney Prompt Engineer."},
                              {"role": "user", "content": prompt_instructions}],
                    temperature=0.7
                )
                return response.choices[0].message.content
            except Exception as e:
                return f"Error: {e}"
        else:
            # --- FIX: DETECT URL HERE AND SCRAPE ---
            url_match = re.search(r'(https?://[^\s]+)', user_text)
            description = user_text
            
            if url_match:
                print(f"🔗 Cloning for Prompt: {url_match.group(0)}")
                scrape_data = scrape_website_context(url_match.group(0))
                # REPLACE the simple URL with the detailed Blueprint
                description = scrape_data['text_summary']

            selected_style = next((s for s in self.website_styles if s["id"] == style_id), self.website_styles[0])
            template = self.env.get_template("website_v1.j2")
            
            body = template.render(
                website_type=description, # Now contains "Navbar: Mac, iPad..."
                style=selected_style["style"],
                layout=selected_style["layout"],
                vibe=selected_style["vibe"],
                nav_style=selected_style["nav_style"],
                animation=selected_style["animation"],
                color_palette=colors
            )
            return f"--- Tech Stack: HTML, CSS, JS ---\n{body}"

    # --- PHASE 2B: GENERATE CODE ---
    # ... inside SentinelOrchestrator class ...

    # --- PHASE 2B: GENERATE CODE ---
    def render_code(self, user_text, style_id, colors):
        intent = self._detect_intent(user_text)

        # ROUTE A: DESIGN EDIT (Prompt Mode)
        if intent == "design_edit":
            prompt = self.render_final_prompt(user_text, style_id, colors)
            return f"\n{prompt}"

        # ROUTE B: WEBSITE BUILDER (Code Mode)
        else:
            # 1. CHECK FOR URL
            url_match = re.search(r'(https?://[^\s]+)', user_text)
            
            # DEFAULT INSTRUCTIONS
            final_instructions = user_text
            
            if url_match:
                url = url_match.group(0)
                print(f"🔗 Cloning Layout from: {url}")
                
                # 2. RUN THE SCRAPER
                scrape_data = scrape_website_context(url)
                blueprint = scrape_data['text_summary']
                
                # 3. INJECT THE BLUEPRINT (The "Clone Command")
                final_instructions = f"""
                *** URGENT: CLONE THIS WEBSITE EXACTLY ***
                You are not designing from scratch. You are porting a design.
                
                SOURCE BLUEPRINT:
                {blueprint}
                
                INSTRUCTIONS:
                1. Header: Create a responsive navbar with EXACTLY these links: {blueprint.split('NAVIGATION BAR LINKS: [')[1].split(']')[0]}
                2. Hero: Use a large, centered layout with the Headline: "{blueprint.split('HERO SECTION TITLE: "')[1].split('"')[0]}"
                3. Sections: Create a distinct <section> for each of the "KEY SECTIONS" listed above.
                4. Content: Use placeholder text (Lorem Ipsum) only if real text is missing, but use the real headlines provided.
                5. Style: Mimic the vibe of the source URL.
                ******************************************
                """

            palette = self._get_smart_palette(user_text, style_id)
            selected_style = next((s for s in self.website_styles if s["id"] == style_id), self.website_styles[0])
            
            palette_str = f"Background: {palette['light']['bg']}, Text: {palette['light']['text']}, Accent: {palette['light']['accent']}, Card: {palette['light']['card']}"

            template = self.env.get_template("web_code_v1.j2")
            instructions = template.render(
                website_type=final_instructions, # <--- The blueprint goes here
                style=selected_style["style"], 
                layout=selected_style["layout"],
                vibe=selected_style["vibe"], 
                nav_style=selected_style["nav_style"],
                animation=selected_style["animation"], 
                color_palette=palette_str
            )
            
            try:
                response = client.chat.completions.create(
                    model="gpt-4o",
                    messages=[
                        {"role": "system", "content": "You are a specialized 'Site Cloner' AI. You reproduce website structures perfectly from text descriptions."},
                        {"role": "user", "content": instructions}
                    ],
                    temperature=0.5 # Lower temperature = More precise cloning, less creativity
                )
                clean_code = response.choices[0].message.content.replace("```html", "").replace("```", "").strip()
                
                safety_css = "<style>nav, header { z-index: 9999 !important; display: flex !important; } .watermark { display: none; }</style>"
                if "</head>" in clean_code:
                    clean_code = clean_code.replace("</head>", safety_css + "\n</head>")
                
                return f"\n{clean_code}"

            except Exception as e:
                return f"Error generating code: {e}"