import logging
from jinja2 import Template, Environment, DictLoader

logger = logging.getLogger(__name__)

DEFAULT_STYLE = """
* {
    box-sizing: border-box;
}

body {
    background: #eef1f7;
    font-family: Arial, Helvetica, sans-serif;
    color: #1f2937;
    line-height: 1.6;
    margin: 0;
    padding: 0;
}

.wrapper {
    width: 100%;
    padding: 40px 16px;
}

.container {
    max-width: 600px;
    margin: auto;
    background: #ffffff;
    border-radius: 16px;
    overflow: hidden;
    box-shadow: 0 8px 30px rgba(0,0,0,.08);
}
"""

DEFAULT_HEADER = """
<style>
.logo-bar {
    background: #ffffff;
    text-align: center;
    padding: 28px 32px 20px;
    border-bottom: 1px solid #eef0f4;
}

.logo-bar img {
    height: 36px;
    width: auto;
}
</style>
<div class="logo-bar">
    <img src="{{ store.logo if store is defined and store.logo else 'https://www.nestcraftliving.com/assets/Image/nestcraft-logo.svg' }}" alt="{{ store.name if store is defined else 'NestCraft Living' }}">
</div>
"""

DEFAULT_FOOTER = """
<style>
.footer {
    padding: 32px;
    text-align: center;
    background: #f9fafb;
    font-size: 13px;
    color: #6b7280;
    border-top: 1px solid #ececec;
}

.footer .legal {
    margin-top: 14px;
    font-size: 12px;
    color: #9ca3af;
}
</style>
<div class="footer">
    Thank you for choosing {{ store.name if store is defined else "NestCraft Living" }} ❤️
    <br><br>
    {% if store is defined and store.email %}
    Need help? Reach us at <a href="mailto:{{ store.email }}" style="color:#2563eb;text-decoration:none;">{{ store.email }}</a>{% if store.phone %} or call {{ store.phone }}{% endif %}.
    {% else %}
    If you have any questions, simply reply to this email — we're happy to help.
    {% endif %}
    <div class="legal">
        © {{ createdAt.split(',')[0].split(' ')[-1] if createdAt is defined else "2026" }} {{ store.name if store is defined else "NestCraft Living" }}. All rights reserved.
    </div>
</div>
"""

DEFAULT_TITLE = """
<style>
.header {
    padding: 48px 32px;
    text-align: center;
    background-color: {{ theme.bgColor if theme is defined and theme.bgColor else "#2563eb" }};
    {% if theme is defined and theme.bgGradientEnd %}
    background: linear-gradient(135deg, {{ theme.bgColor if theme.bgColor else "#3b82f6" }}, {{ theme.bgGradientEnd }});
    {% endif %}
}
.header .icon-circle {
    width: 64px;
    height: 64px;
    line-height: 64px;
    border-radius: 50%;
    background: {{ theme.iconBg if theme is defined and theme.iconBg else "rgba(255,255,255,0.2)" }};
    display: inline-block;
    margin-bottom: 24px;
}
.header .checkmark {
    color: {{ theme.fontColor if theme is defined and theme.fontColor else "#ffffff" }};
    font-size: 26px;
    line-height: 64px;
}
.header .title {
    color: {{ theme.fontColor if theme is defined and theme.fontColor else "#ffffff" }};
    font-size: {{ theme.titleFontSize if theme is defined and theme.titleFontSize else "26px" }};
    font-weight: {{ theme.titleFontWeight if theme is defined and theme.titleFontWeight else "700" }};
    margin: 0 0 10px 0;
    font-family: Arial, Helvetica, sans-serif;
}
.header .subheading {
    color: {{ theme.subFontColor if theme is defined and theme.subFontColor else "rgba(255,255,255,0.85)" }};
    font-size: {{ theme.subFontSize if theme is defined and theme.subFontSize else "15px" }};
    font-weight: {{ theme.subFontWeight if theme is defined and theme.subFontWeight else "400" }};
    margin: 0;
    font-family: Arial, Helvetica, sans-serif;
}
</style>
<div class="header">
    <div class="icon-circle">
        <span class="checkmark">&#10003;</span>
    </div>
    <h1 class="title">
        {{ title if title is defined and title else "Order Confirmed" }}
    </h1>
    <p class="subheading">
        {{ subheading if subheading is defined and subheading else "Thanks for your purchase, " ~ (customer.name if customer is defined and customer.name else "there") ~ "!" }}
    </p>
</div>
"""

async def build_rendered_notification_html(db, body_html: str, context: dict, titleTemplate: dict) -> str:
    """
    Retrieves the header and footer templates from the database (or defaults if missing),
    registers them so {% include "header.html" %} / {% include "footer.html" %} in body_html
    can resolve them, then renders.
    """
    # 1. Fetch header template
    header_doc = await db["cms_proposal"].find_one({"templateId": "header", "isActive": True})
    if not header_doc:
        header_doc = await db["cms_proposal"].find_one({"templateId": "header"})
    header_html = header_doc["html"] if header_doc and header_doc.get("html") else DEFAULT_HEADER

    # 2. Fetch footer template
    footer_doc = await db["cms_proposal"].find_one({"templateId": "footer", "isActive": True})
    if not footer_doc:
        footer_doc = await db["cms_proposal"].find_one({"templateId": "footer"})
    footer_html = footer_doc["html"] if footer_doc and footer_doc.get("html") else DEFAULT_FOOTER

    htmlstr = Template(header_html).render(**titleTemplate)

    # 3. Build an Environment whose loader can resolve the {% include %} names
    #    used inside body_html — this is the piece that was missing.
    env = Environment(loader=DictLoader({
        "header.html": htmlstr,
        "footer.html": footer_html,
    }))

    # 4. Render body_html through that environment (not plain Template()),
    #    so includes work, and pass context straight through — no need to
    #    nest header/footer into it at all.
    template = env.from_string(body_html)

    newctx = {**context, **titleTemplate,}

    
    return template.render(**newctx)

async def get_admin_theme(db) -> str:
    
    admin_theme = await db["email_themes"].find_one({"document_key": "email_theme"})
    
    return admin_theme["payload"]["email_theme"]