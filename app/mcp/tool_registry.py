"""Explicit, shared MCP contracts. Remote callers receive an allowlisted profile."""

from contextvars import ContextVar
from dataclasses import dataclass


remote_connection: ContextVar[str | None] = ContextVar("mcp_remote_connection", default=None)
active_public_tool: ContextVar[str | None] = ContextVar("mcp_active_public_tool", default=None)


@dataclass(frozen=True)
class ToolPolicy:
    read_only: bool
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False
    public: bool = False
    permissions: tuple[str, ...] = ()

    def annotations(self) -> dict[str, bool]:
        return {"readOnlyHint": self.read_only, "destructiveHint": self.destructive,
                "idempotentHint": self.idempotent, "openWorldHint": self.open_world}


def _read(*permissions: str, public: bool = True) -> ToolPolicy:
    return ToolPolicy(True, idempotent=True, public=public, permissions=permissions)


def _write(*permissions: str, public: bool = False, destructive: bool = False, open_world: bool = False) -> ToolPolicy:
    return ToolPolicy(False, destructive=destructive, open_world=open_world, public=public, permissions=permissions)


TOOLS = {
    "whoami": _read(), "list_businesses": _read(), "get_selected_business": _read(),
    "login": _write(), "select_business": _write(public=True), "clear_business_selection": _write(public=True),
    "hotel_list_room_types": _read("hotel.properties.read", "hotel.rooms.read"),
    "hotel_list_rooms": _read("hotel.rooms.read"),
    "hotel_list_bookings": _read("hotel.reservations.read"), "hotel_get_booking": _read("hotel.reservations.read"),
    "hotel_get_analytics": _read("hotel.reservations.read", public=False),
    "hotel_list_guests": _read("hotel.reservations.read", public=False),
    "hotel_list_housekeeping": _read("hotel.operations.read", public=False), "hotel_list_maintenance": _read("hotel.operations.read", public=False),
    "hotel_prepare_invoice": _write("hotel.finance.manage", destructive=True),
    "hotel_issue_invoice": _write("hotel.finance.manage", destructive=True),
    "finance_review_totals": _read("finance.register.read", public=False),
    "hotel_read_invoice": _read("hotel.finance.read", public=False), "hotel_download_invoice": _read("hotel.finance.read", public=False),
    "hotel_create_booking": _write("hotel.reservations.manage"), "hotel_update_booking_status": _write("hotel.reservations.manage", public=True, destructive=True),
    "hotel_create_guest": _write("hotel.reservations.manage"),
    "cms_list_pages": _read("publishing.pages.read"), "cms_list_blogs": _read("publishing.pages.read"),
    "cms_list_blog_categories": _read("publishing.pages.read", public=False),
    "cms_list_content_types": _read("publishing.pages.read", public=False), "cms_list_content_entries": _read("publishing.pages.read", public=False),
    "cms_create_page": _write("publishing.pages.draft", "publishing.pages.manage", public=True, open_world=True),
    "cms_create_blog": _write("publishing.pages.manage", open_world=True),
    "kalp_api_search_endpoints": _read(public=False), "kalp_api_call": _write(destructive=True, open_world=True),
    "ecommerce_overview": _read("commerce.catalog.read", public=False),
    "ecommerce_list_customers": _read("commerce.customers.read", public=False),
    "ecommerce_list_categories": _read("commerce.catalog.read"), "ecommerce_list_attribute_sets": _read("commerce.catalog.read"),
    "ecommerce_attribute_authoring_context": _read("commerce.catalog.read"),
    "ecommerce_list_products": _read("commerce.catalog.read"), "ecommerce_get_product": _read("commerce.catalog.read"),
    "ecommerce_create_category": _write("commerce.catalog.manage"), "ecommerce_create_attribute_set": _write("commerce.catalog.manage"),
    "ecommerce_create_product": _write("commerce.catalog.manage", public=True, open_world=True),
    "ecommerce_update_category": _write("commerce.catalog.manage", public=True, destructive=True, open_world=True),
    "ecommerce_update_attribute_set": _write("commerce.catalog.manage", public=True, destructive=True),
    "ecommerce_update_product": _write("commerce.catalog.manage", public=True, destructive=True, open_world=True),
    "ecommerce_delete_category": _write("commerce.catalog.manage", destructive=True), "ecommerce_delete_product": _write("commerce.catalog.manage", destructive=True),
    "ecommerce_list_brands": _read("commerce.catalog.read", public=False), "ecommerce_list_collections": _read("commerce.catalog.read", public=False),
    "ecommerce_create_brand": _write("commerce.catalog.manage"), "ecommerce_create_collection": _write("commerce.catalog.manage"),
    "ecommerce_list_coupons": _read("commerce.pricing.read", public=False), "ecommerce_create_coupon": _write("commerce.pricing.manage"),
    "ecommerce_delete_coupon": _write("commerce.pricing.manage", destructive=True), "ecommerce_list_reviews": _read("commerce.catalog.read", public=False),
    "ecommerce_list_orders": _read("commerce.orders.read"), "ecommerce_get_order": _read("commerce.orders.read", public=False),
    "ecommerce_update_order_status": _write("commerce.orders.manage", destructive=True), "ecommerce_cancel_order": _write("commerce.orders.manage", destructive=True),
    "ecommerce_issue_order_invoice": _write("commerce.orders.manage", destructive=True), "ecommerce_list_invoices": _read(public=False),
    "ecommerce_list_fulfillments": _read("commerce.fulfillment.read", public=False),
    "ecommerce_update_fulfillment_status": _write("commerce.fulfillment.manage", public=True, destructive=True),
    "ecommerce_list_shipments": _read(public=False), "ecommerce_list_returns": _read(public=False),
    "ecommerce_list_payments": _read(public=False), "ecommerce_list_refunds": _read(public=False),
    "ecommerce_list_warehouses": _read(public=False), "ecommerce_adjust_stock": _write(destructive=True),
    "ecommerce_list_stock_levels": _read(public=False), "ecommerce_list_vendors": _read(public=False), "ecommerce_list_tax_profiles": _read(public=False),
}

# The public variants force draft-only writes and never perform public publishing.
PUBLIC_OVERRIDES = {
    "cms_create_page": _write("publishing.pages.draft", "publishing.pages.manage", public=True),
    "ecommerce_create_product": _write("commerce.catalog.manage", public=True),
}


def policy_for(name: str, *, public: bool = False) -> ToolPolicy | None:
    return PUBLIC_OVERRIDES.get(name, TOOLS.get(name)) if public else TOOLS.get(name)


def public_inventory() -> list[dict]:
    return [{"name": name, "public": policy.public, "annotations": policy.annotations(), "permissions": list(policy.permissions), "approvalRequired": policy.public and policy.destructive}
            for name in sorted(TOOLS) if (policy := policy_for(name, public=True)) is not None]
