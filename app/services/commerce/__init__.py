"""
Commerce service module.

During the transition phase, this re-exports from both:
- Individual entity service files (for migrated functions)
- services/commerce_legacy.py (for unmigrated functions)
"""

# ── Migrated — from individual entity files ────────────────────────────

from app.services.commerce.categories import (
    _serialize_category,
    list_categories, get_category_detail, get_category_by_slug,
    create_category, update_category, delete_category, delete_all_categories,
)
from app.services.commerce.manufacturers import (
    _serialize_manufacturer,
    list_manufacturers, get_manufacturer_detail,
    create_manufacturer, update_manufacturer, delete_manufacturer,
)
from app.services.commerce.vendors import (
    list_vendors, create_vendor,
)
from app.services.commerce.collections import (
    list_collections, create_collection,
)
from app.services.commerce.brands import (
    list_brands, get_brand_detail,
    create_brand, update_brand, delete_brand,
)
from app.services.commerce.attribute_sets import (
    list_attribute_sets, get_attribute_authoring_context, create_attribute_set, update_attribute_set,
    delete_attribute_set, bulk_import_attribute_sets,
)
from app.services.commerce.warehouses import list_warehouses, create_warehouse
from app.services.commerce.products import (
    list_products, list_variants_for_products, get_product_detail, get_product_by_slug,
    create_product, update_product, delete_product, delete_all_products,
)
from app.services.commerce.overview import (
    get_overview,
)
from app.services.commerce.commerce_shared import (
    list_stock_levels, list_stock_ledger, adjust_stock,
    create_warehouse_stock, create_stock_ledger_entry,
    list_tax_profiles, create_tax_profile,
    list_price_lists, create_price_list, create_price_list_item,
    list_coupons, create_coupon, update_coupon, delete_coupon, validate_coupon,
    list_orders, create_order, _order_or_raise,
    update_order, delete_order,
    get_order_finance_detail, issue_order_invoice,
    list_fulfillments, create_fulfillment, update_fulfillment_status,
    list_shipments, create_shipment, update_shipment_status,
    list_payments, record_payment,
    list_refunds, record_refund,
    list_returns, get_return_detail, create_return, update_return_status,
    list_invoices,
    list_settlements, get_settlement_detail, create_settlement,
    update_settlement_status,
    update_order_status, process_order,
)

# ── Not yet migrated — from commerce_legacy.py ─────────────────────────

from app.services.commerce_legacy import (  # type: ignore[import]
    _value, _iso, _dedupe_strings, is_valid_mongo_id,
    _serialize_vendor, _serialize_collection,
    _serialize_warehouse, _serialize_warehouse_stock,
    _serialize_stock_ledger_entry, _serialize_tax_profile,
    _serialize_price_list, _serialize_price_list_item,
    _serialize_coupon,
)
