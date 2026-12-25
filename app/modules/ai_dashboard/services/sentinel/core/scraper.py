import requests
from bs4 import BeautifulSoup
import re
from urllib.parse import urljoin

def scrape_website_context(url):
    try:
        # 1. Impersonate Browser
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8'
        }
        response = requests.get(url, headers=headers, timeout=15)
        soup = BeautifulSoup(response.text, 'html.parser')
        
        # 2. Extract Structure
        title = soup.title.string.strip() if soup.title else "Website"
        
        # 3. Detect Tech Stack (Look for clues in code)
        html_str = str(soup).lower()
        stack_hints = []
        if "wp-content" in html_str: stack_hints.append("WordPress Structure")
        if "bootstrap" in html_str: stack_hints.append("Bootstrap Framework")
        if "tailwind" in html_str: stack_hints.append("Tailwind CSS")
        if "react" in html_str or "next" in html_str: stack_hints.append("React / Next.js")
        if "shopify" in html_str: stack_hints.append("Shopify E-commerce")
        
        detected_stack = ", ".join(stack_hints) if stack_hints else "Standard HTML5/CSS3"

        # 4. Extract Images (Product & Hero Images)
        image_urls = []
        for img in soup.find_all('img', limit=20):
            src = img.get('src')
            if src and "logo" not in src.lower() and "icon" not in src.lower():
                # Convert relative URL to absolute
                full_url = urljoin(url, src)
                if len(full_url) < 300: # Skip massive base64 strings
                    image_urls.append(full_url)
        
        # Keep top 4 distinct images for the clone
        valid_images = list(set(image_urls))[:4]

        # 5. Extract Navigation
        nav_links = [a.get_text().strip() for a in soup.find_all('a', limit=50) 
                    if len(a.get_text().strip()) > 2 and len(a.get_text().strip()) < 20][:6]
        
        # 6. Extract Headlines (Content)
        headlines = [h.get_text().strip() for h in soup.find_all(['h1', 'h2', 'h3']) 
                    if len(h.get_text().strip()) > 5][:6]

        # 7. Colors
        hex_colors = re.findall(r'#(?:[0-9a-fA-F]{3}){1,2}\b', html_str)
        unique_colors = list(set(hex_colors))[:5]
        
        # 8. Build the Master Blueprint
        blueprint = f"""
        TARGET: {title}
        DETECTED STACK: {detected_stack}
        
        STRUCTURE:
        - Navigation: {', '.join(nav_links)}
        - Hero/Main Text: {headlines[0] if headlines else 'Welcome'}
        - Key Sections: {', '.join(headlines[1:])}
        
        ASSETS (USE THESE EXACT URLS):
        """
        for i, img in enumerate(valid_images):
            blueprint += f"\n- Image {i+1}: {img}"
            
        print(f"✅ Scraped: {title} | Images Found: {len(valid_images)}")
        
        return {
            "text_summary": blueprint,
            "colors": unique_colors,
            "images": valid_images,
            "stack": detected_stack
        }

    except Exception as e:
        print(f"❌ Scrape Error: {e}")
        return {"text_summary": f"Could not scrape {url}", "colors": [], "images": [], "stack": "HTML5"}