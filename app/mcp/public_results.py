"""Allowlisted public tool results. Domain API records remain unchanged."""

import json
from mcp.types import TextContent


_ENVELOPES = {"data", "items", "results", "products", "categories", "attributeSets", "attribute_sets", "attributes",
              "rooms", "roomTypes", "room_types", "bookings", "orders", "pages", "blogs", "businesses", "pagination"}
_COMMON = {"success", "ok", "total", "count", "page", "perPage", "limit", "hasMore", "has_more"}
_IDENTITY = {"id", "_id", "slug", "name", "display_name", "business_type", "vertical_packs", "status"}
_FIELDS = {
    "whoami": {"authenticated", "auth_mode", "role", "tenant_slug", "allowed_tools"},
    "list_businesses": {"slug", "display_name", "business_type", "vertical_packs", "status"},
    "select_business": {"selected", "slug", "display_name", "business_type"},
    "get_selected_business": {"selected", "business", "slug", "display_name", "business_type"},
    "clear_business_selection": {"cleared"},
    "hotel_list_room_types": {"id", "_id", "name", "room_type_name", "capacity", "status", "price", "base_rate"},
    "hotel_list_rooms": {"id", "_id", "room_number", "room_type_id", "room_type_name", "status", "floor"},
    "hotel_list_bookings": {"id", "_id", "booking_id", "booking_number", "status", "check_in", "check_out", "room_type_name", "room_number", "nights", "adults", "children", "grand_total", "currency"},
    "hotel_get_booking": {"id", "_id", "booking_id", "booking_number", "status", "check_in", "check_out", "room_type_name", "room_number", "nights", "adults", "children", "grand_total", "currency"},
    "hotel_update_booking_status": {"id", "_id", "booking_id", "booking_number", "status"},
    "ecommerce_update_fulfillment_status": {"id", "_id", "status", "fulfillmentStatus", "fulfillment_status", "orderId", "order_id"},
    "ecommerce_list_orders": {"id", "_id", "orderNumber", "order_number", "status", "paymentStatus", "payment_status", "fulfillmentStatus", "fulfillment_status", "total", "grandTotal", "grand_total", "currency", "totals", "subtotal", "tax", "shipping", "discount"},
    "cms_list_pages": {"id", "_id", "slug", "title", "status", "isPublished"},
    "cms_list_blogs": {"id", "_id", "slug", "title", "status", "isPublished"},
    "cms_create_page": {"slug", "pageSlug", "revisionId", "revisionNumber", "state", "title", "status", "isPublished"},
}
_CATALOG = _IDENTITY | {"sku", "key", "label", "type", "required", "enabled", "options", "attributes", "appliesTo", "productTypeKey",
                       "productTypes", "attributeSets", "attributeSetIds", "categoryIds", "primaryCategoryId", "parentId",
                       "productType", "price", "compareAtPrice", "currency", "pricing", "variants", "optionValues", "attributeValues"}
for _name in ("ecommerce_list_categories", "ecommerce_list_attribute_sets", "ecommerce_attribute_authoring_context",
              "ecommerce_list_products", "ecommerce_get_product", "ecommerce_create_product", "ecommerce_update_category", "ecommerce_update_attribute_set", "ecommerce_update_product"):
    _FIELDS[_name] = _CATALOG


def _project(value, fields: set[str], depth: int = 0):
    if depth > 8:
        return None
    if isinstance(value, list):
        return [_project(item, fields, depth + 1) for item in value[:100]]
    if isinstance(value, dict):
        return {key: _project(item, fields, depth + 1) for key, item in value.items()
                if key in fields or key in _ENVELOPES or key in _COMMON}
    if isinstance(value, str):
        return value[:2000]
    return value


def public_result(name: str, content):
    fields = _FIELDS.get(name)
    if fields is None:
        raise ValueError("This operation has no reviewed public response contract.")
    result = []
    for item in content:
        if not isinstance(item, TextContent):
            raise ValueError("This response type is unavailable through the public connection.")
        try:
            decoded = json.loads(item.text)
        except (ValueError, TypeError):
            raise ValueError("The service returned an unsupported response format.") from None
        result.append(TextContent(type="text", text=json.dumps(_project(decoded, fields), ensure_ascii=False)))
    return result
