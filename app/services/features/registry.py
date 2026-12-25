"""Standard Feature Registry (Single Source of Truth) - Python Backend

Defines all standard features, their categories, core flags,
dependencies (requires / enhances), legacy key mappings, and bound API endpoints.
No feature key may be hardcoded as a loose string elsewhere; always import from this registry.
"""
from dataclasses import dataclass, field
from typing import Literal

FEATURE_CATALOG = "catalog"
FEATURE_BASIC_CART = "basic_cart"
FEATURE_SMART_CART = "smart_cart"
FEATURE_BASIC_CHECKOUT = "basic_checkout"
FEATURE_EXPRESS_CHECKOUT = "express_checkout"
FEATURE_SHIPPING = "shipping"
FEATURE_SHIPPING_RULES = "shipping_rules"
FEATURE_ORDER_TRACKING = "order_tracking"
FEATURE_RETURNS_REFUNDS = "returns_refunds"
FEATURE_INVENTORY_STOCK = "inventory_stock"
FEATURE_ONLINE_PAYMENTS = "online_payments"
FEATURE_COD_PAYMENT = "cod_payment"
FEATURE_COD_RULES = "cod_rules"
FEATURE_COUPONS_PROMOS = "coupons_promos"
FEATURE_CUSTOMER_ACCOUNTS = "customer_accounts"
FEATURE_WISHLIST = "wishlist"
FEATURE_REVIEWS_RATINGS = "reviews_ratings"
FEATURE_ABANDONED_CART = "abandoned_cart"
FEATURE_WHATSAPP_CHAT = "whatsapp_chat"
FEATURE_NEWSLETTER = "newsletter"
FEATURE_MULTI_CURRENCY = "multi_currency"
FEATURE_MULTI_LANGUAGE = "multi_language"
FEATURE_CMS_EDIT_MODE = "cms_edit_mode"
FEATURE_GST_INVOICING = "gst_invoicing"
FEATURE_SEO_METADATA = "seo_metadata"

FeatureCategory = Literal[
    "storefront",
    "checkout",
    "fulfillment",
    "operations",
    "payments",
    "growth",
    "marketing",
]


@dataclass(frozen=True)
class FeatureDefinition:
    key: str
    label: str
    category: FeatureCategory
    category_label: str
    description: str
    core: bool
    default_enabled: bool
    requires: list[str] = field(default_factory=list)
    enhances: list[str] = field(default_factory=list)
    legacy_keys: list[str] = field(default_factory=list)
    bound_cms_sections: list[str] = field(default_factory=list)
    api_prefixes: list[str] = field(default_factory=list)
    consequence_when_off: str = ""


FEATURE_REGISTRY: dict[str, FeatureDefinition] = {
    FEATURE_CATALOG: FeatureDefinition(
        key=FEATURE_CATALOG,
        label="Product Catalog & Collections",
        category="storefront",
        category_label="Catalog & Storefront",
        description="Product listings, detail pages, categories, search, variants, and product grids.",
        core=False,
        default_enabled=True,
        requires=[],
        enhances=[FEATURE_SEO_METADATA],
        legacy_keys=["products_catalog", "commerce.catalog", "enabled_modules.ecommerce"],
        bound_cms_sections=["product-grid", "featured-products", "category-grid", "product-detail", "product-specs"],
        consequence_when_off="Product catalog pages, grids, and dependent commerce features (cart, checkout, inventory, wishlist, reviews) are disabled.",
    ),
    FEATURE_BASIC_CART: FeatureDefinition(
        key=FEATURE_BASIC_CART,
        label="Basic Cart Engine",
        category="storefront",
        category_label="Catalog & Storefront",
        description="Dedicated /cart page, order item management, quantity updates, and cart subtotal calculation.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_CATALOG],
        enhances=[],
        legacy_keys=["commerce.cart", "cart"],
        bound_cms_sections=["cart", "cart-page"],
        api_prefixes=["/api/commerce/cart"],
        consequence_when_off="Dedicated /cart page and dependent cart/checkout features are disabled.",
    ),
    FEATURE_SMART_CART: FeatureDefinition(
        key=FEATURE_SMART_CART,
        label="Smart Slide-Out Cart Drawer",
        category="storefront",
        category_label="Catalog & Storefront",
        description="Interactive slide-out cart drawer, quick line-item adjustments, and customer order notes.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_BASIC_CART],
        enhances=[],
        legacy_keys=["smart_cart", "platform.features.smart_cart"],
        consequence_when_off="Slide-out drawer is disabled; clicking cart links navigates directly to the full /cart page.",
    ),
    FEATURE_BASIC_CHECKOUT: FeatureDefinition(
        key=FEATURE_BASIC_CHECKOUT,
        label="Standard Multi-Step Checkout",
        category="checkout",
        category_label="Checkout & Payments",
        description="Standard /checkout flow, customer contact details, address collection, and order submission.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_BASIC_CART],
        enhances=[],
        legacy_keys=["commerce.checkout", "checkout"],
        bound_cms_sections=["checkout"],
        api_prefixes=["/api/commerce/checkout/quotes", "/api/commerce/checkout/orders"],
        consequence_when_off="Standard /checkout flow and dependent payment, shipping, express checkout, and GST invoicing features are disabled.",
    ),
    FEATURE_EXPRESS_CHECKOUT: FeatureDefinition(
        key=FEATURE_EXPRESS_CHECKOUT,
        label="Express / 1-Click Checkout",
        category="checkout",
        category_label="Checkout & Payments",
        description="Direct 'Buy Now' one-click checkout modal bypassing the full shopping bag.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_BASIC_CHECKOUT],
        enhances=[FEATURE_ONLINE_PAYMENTS],
        legacy_keys=["express_checkout", "platform.features.express_checkout"],
        consequence_when_off="'Buy Now' buttons are hidden; shoppers add items to cart and use normal multi-step checkout.",
    ),
    FEATURE_SHIPPING: FeatureDefinition(
        key=FEATURE_SHIPPING,
        label="Shipping & Delivery Management",
        category="fulfillment",
        category_label="Fulfillment & Logistics",
        description="Shipping step in checkout, delivery fee calculation, and courier integration dispatch.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_BASIC_CHECKOUT],
        enhances=[],
        legacy_keys=["shipping_delivery", "commerce.shipping.local", "platform.features.shipping_delivery"],
        consequence_when_off="Shipping step is bypassed; orders are placed without shipping fees or courier assignments.",
    ),
    FEATURE_SHIPPING_RULES: FeatureDefinition(
        key=FEATURE_SHIPPING_RULES,
        label="Advanced Shipping Zones & Rules",
        category="fulfillment",
        category_label="Fulfillment & Logistics",
        description="Geographic zone rate tiers, weight thresholds, and free shipping conditions.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_SHIPPING],
        enhances=[],
        legacy_keys=["shipping_rules", "commerce.shipping.rules"],
        consequence_when_off="Falls back to flat shipping cost or zero; custom zone tables are skipped.",
    ),
    FEATURE_ORDER_TRACKING: FeatureDefinition(
        key=FEATURE_ORDER_TRACKING,
        label="Live Shipment Tracking",
        category="fulfillment",
        category_label="Fulfillment & Logistics",
        description="Real-time courier tracking updates, tracking URL links, and customer delivery alerts.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_SHIPPING],
        enhances=[],
        legacy_keys=["order_tracking", "platform.features.order_tracking"],
        consequence_when_off="Live courier tracking widgets are hidden; orders display standard status labels.",
    ),
    FEATURE_RETURNS_REFUNDS: FeatureDefinition(
        key=FEATURE_RETURNS_REFUNDS,
        label="Returns & Exchange Workflows",
        category="fulfillment",
        category_label="Fulfillment & Logistics",
        description="Self-service customer return requests, reverse pickup scheduling, and RMA approvals.",
        core=False,
        default_enabled=False,
        requires=[FEATURE_SHIPPING],
        enhances=[FEATURE_CUSTOMER_ACCOUNTS],
        legacy_keys=["returns_refunds", "platform.features.returns_refunds"],
        consequence_when_off="Return request actions are hidden from customer accounts and orders.",
    ),
    FEATURE_INVENTORY_STOCK: FeatureDefinition(
        key=FEATURE_INVENTORY_STOCK,
        label="Multi-Warehouse Inventory Control",
        category="operations",
        category_label="Inventory & Operations",
        description="Warehouse stock tracking, atomic checkout stock reservation, and low-stock alerts.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_CATALOG],
        enhances=[FEATURE_BASIC_CHECKOUT],
        legacy_keys=["inventory_stock", "commerce.inventory", "platform.features.inventory_stock"],
        consequence_when_off="Out-of-stock guards and stock decrementing are skipped; items remain orderable.",
    ),
    FEATURE_ONLINE_PAYMENTS: FeatureDefinition(
        key=FEATURE_ONLINE_PAYMENTS,
        label="Online Payment Gateways",
        category="payments",
        category_label="Payments & Taxes",
        description="Accept UPI, Cards, Netbanking, and Wallets via Razorpay, Stripe, Authorize.Net, or Cashfree.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_BASIC_CHECKOUT],
        enhances=[],
        legacy_keys=["online_payments", "commerce.payments.razorpay", "commerce.payments.stripe", "platform.features.online_payments"],
        api_prefixes=["/api/commerce/checkout/payment-intents"],
        consequence_when_off="Online payment radio choices are hidden; checkout relies strictly on Cash on Delivery / Offline.",
    ),
    FEATURE_COD_PAYMENT: FeatureDefinition(
        key=FEATURE_COD_PAYMENT,
        label="Cash on Delivery (COD)",
        category="payments",
        category_label="Payments & Taxes",
        description="Allow customers to place orders with payment due upon physical delivery.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_BASIC_CHECKOUT],
        enhances=[],
        legacy_keys=["cod_payment", "cod", "platform.features.cod_payment"],
        consequence_when_off="COD radio button is hidden; orders must be prepaid online.",
    ),
    FEATURE_COD_RULES: FeatureDefinition(
        key=FEATURE_COD_RULES,
        label="COD Restrictions & Surcharges",
        category="payments",
        category_label="Payments & Taxes",
        description="Maximum order amount limit for COD, handling surcharge fee, and pincode eligibility checks.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_COD_PAYMENT],
        enhances=[FEATURE_SHIPPING],
        legacy_keys=["cod_rules"],
        consequence_when_off="No COD surcharge fee is added; no order amount or pincode restrictions are placed on COD.",
    ),
    FEATURE_COUPONS_PROMOS: FeatureDefinition(
        key=FEATURE_COUPONS_PROMOS,
        label="Coupons & Promotional Rules",
        category="growth",
        category_label="Growth & Marketing",
        description="Discount codes, percentage/fixed cart discounts, and minimum cart value voucher rules.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_BASIC_CART],
        enhances=[FEATURE_BASIC_CHECKOUT],
        legacy_keys=["coupons_promos", "commerce.coupons", "platform.features.coupons_promos"],
        api_prefixes=["/api/commerce/coupons"],
        consequence_when_off="Coupon input box is hidden at cart/checkout; discount validations return 0.",
    ),
    FEATURE_CUSTOMER_ACCOUNTS: FeatureDefinition(
        key=FEATURE_CUSTOMER_ACCOUNTS,
        label="Customer Accounts & History",
        category="growth",
        category_label="Growth & Marketing",
        description="Customer registration, password/OTP login, address book, and past order history.",
        core=False,
        default_enabled=True,
        requires=[],
        enhances=[FEATURE_BASIC_CHECKOUT],
        legacy_keys=["customer_accounts", "commerce.customer-accounts", "platform.features.customer_accounts"],
        api_prefixes=["/api/auth/customer", "/api/commerce/customer"],
        consequence_when_off="Login/account navigation is hidden; checkout runs strictly in guest mode.",
    ),
    FEATURE_WISHLIST: FeatureDefinition(
        key=FEATURE_WISHLIST,
        label="Wishlist & Save for Later",
        category="growth",
        category_label="Growth & Marketing",
        description="Heart bookmarks on product cards and dedicated /wishlist saved products view.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_CATALOG],
        enhances=[FEATURE_CUSTOMER_ACCOUNTS],
        legacy_keys=["wishlist_save", "commerce.wishlist", "platform.features.wishlist_save", "wishlist"],
        bound_cms_sections=["wishlist"],
        consequence_when_off="Wishlist heart buttons are hidden; /wishlist redirects to /shop.",
    ),
    FEATURE_REVIEWS_RATINGS: FeatureDefinition(
        key=FEATURE_REVIEWS_RATINGS,
        label="Product Reviews & Ratings",
        category="growth",
        category_label="Growth & Marketing",
        description="Customer star ratings, photo reviews, testimonials carousel, and feedback moderation.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_CATALOG],
        enhances=[FEATURE_CUSTOMER_ACCOUNTS],
        legacy_keys=["reviews_ratings", "commerce.reviews", "platform.features.reviews_ratings", "reviews"],
        bound_cms_sections=["customer-reviews", "reviews", "testimonials"],
        api_prefixes=["/api/commerce/reviews"],
        consequence_when_off="Review star badges and testimonial sections are hidden on storefront.",
    ),
    FEATURE_ABANDONED_CART: FeatureDefinition(
        key=FEATURE_ABANDONED_CART,
        label="Abandoned Cart Recovery",
        category="growth",
        category_label="Growth & Marketing",
        description="Automated email alerts and discount reminders sent to shoppers who left items in checkout.",
        core=False,
        default_enabled=False,
        requires=[FEATURE_BASIC_CART],
        enhances=[FEATURE_CUSTOMER_ACCOUNTS],
        legacy_keys=["abandoned_cart", "platform.features.abandoned_cart"],
        consequence_when_off="Background cron job skips abandoned cart reminders for this store.",
    ),
    FEATURE_WHATSAPP_CHAT: FeatureDefinition(
        key=FEATURE_WHATSAPP_CHAT,
        label="WhatsApp Floating CTA & Alerts",
        category="growth",
        category_label="Growth & Marketing",
        description="Floating WhatsApp support widget (bottom-right) and direct catalog sharing.",
        core=False,
        default_enabled=False,
        requires=[],
        enhances=[],
        legacy_keys=["whatsapp_chat", "platform.features.whatsapp_chat", "whatsapp-cta"],
        consequence_when_off="Floating WhatsApp button is completely hidden from the storefront.",
    ),
    FEATURE_NEWSLETTER: FeatureDefinition(
        key=FEATURE_NEWSLETTER,
        label="Newsletter Signup",
        category="growth",
        category_label="Growth & Marketing",
        description="Newsletter email subscription forms, promo lead capture, and footer signup widgets.",
        core=False,
        default_enabled=True,
        requires=[],
        enhances=[],
        legacy_keys=["newsletter", "newsletter-capture"],
        bound_cms_sections=["newsletter"],
        api_prefixes=["/api/marketing/newsletter"],
        consequence_when_off="Newsletter subscription sections are hidden from storefront rendering.",
    ),
    FEATURE_MULTI_CURRENCY: FeatureDefinition(
        key=FEATURE_MULTI_CURRENCY,
        label="Multi-Currency & Conversion",
        category="storefront",
        category_label="Catalog & Storefront",
        description="Currency selector dropdown with dynamic exchange rates and localized price symbols.",
        core=False,
        default_enabled=False,
        requires=[],
        enhances=[FEATURE_BASIC_CHECKOUT],
        legacy_keys=["multi_currency", "platform.features.multi_currency"],
        consequence_when_off="Currency selector is hidden; all storefront prices render in tenant default currency.",
    ),
    FEATURE_MULTI_LANGUAGE: FeatureDefinition(
        key=FEATURE_MULTI_LANGUAGE,
        label="Multi-Language (i18n)",
        category="storefront",
        category_label="Catalog & Storefront",
        description="Language selector (/en, /hi), localized content routing, and translated UI strings.",
        core=False,
        default_enabled=True,
        requires=[],
        enhances=[],
        legacy_keys=["multi_language", "blueprint.localization.languages"],
        consequence_when_off="Language switcher is hidden; store renders strictly in primary default language.",
    ),
    FEATURE_CMS_EDIT_MODE: FeatureDefinition(
        key=FEATURE_CMS_EDIT_MODE,
        label="Visual CMS In-Browser Editing",
        category="operations",
        category_label="Inventory & Operations",
        description="Bottom Edit Mode pill, Admin Topbar, and live in-browser section drafting.",
        core=False,
        default_enabled=True,
        requires=[],
        enhances=[],
        legacy_keys=["cms_edit_mode", "studio"],
        consequence_when_off="Admin edit pills and editing wrappers are suppressed for storefront visitors and staff.",
    ),
    FEATURE_GST_INVOICING: FeatureDefinition(
        key=FEATURE_GST_INVOICING,
        label="GST Invoicing & Tax Calculations",
        category="operations",
        category_label="Inventory & Operations",
        description="Automated GST tax invoice PDF generation, HSN/SAC codes, and tax line itemization.",
        core=False,
        default_enabled=True,
        requires=[FEATURE_BASIC_CHECKOUT],
        enhances=[],
        legacy_keys=["gst_invoicing", "platform.features.gst_invoicing"],
        consequence_when_off="Order records store basic line totals without generating GST tax invoices.",
    ),
    FEATURE_SEO_METADATA: FeatureDefinition(
        key=FEATURE_SEO_METADATA,
        label="SEO Metadata & Sitemaps",
        category="marketing",
        category_label="Growth & Marketing",
        description="Dynamic /sitemap.xml, OpenGraph social cards, JSON-LD structured data, and canonical tags.",
        core=False,
        default_enabled=True,
        requires=[],
        enhances=[FEATURE_CATALOG],
        legacy_keys=["seo_metadata", "seo-suite", "platform.features.seo_metadata"],
        consequence_when_off="Emits minimal baseline fallback meta tags; hides rich JSON-LD schema snippets.",
    ),
}

ALL_FEATURE_KEYS = list(FEATURE_REGISTRY.keys())

