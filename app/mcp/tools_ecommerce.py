"""
Ecommerce MCP tools for kalp-business-api.

Covers Catalog (products, categories, attribute sets, brands, collections,
reviews), Pricing & Promotions (coupons), Orders & Fulfillment (orders,
invoices, fulfillments, shipments, returns, payments, refunds), and Inventory
& Operations (warehouses, stock levels/ledger, vendors, tax profiles).
"""

from __future__ import annotations

import re
from typing import Any

from mcp.server.fastmcp import FastMCP

from app.mcp.kalp_client import api_request, resolve_business, tenant_headers


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")


def register_ecommerce_tools(mcp: FastMCP) -> None:
    """Register all Ecommerce vertical tools on the FastMCP instance."""

    # -----------------------------------------------------------------------
    # Overview & Customers
    # -----------------------------------------------------------------------

    @mcp.tool()
    async def ecommerce_overview(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """Get ecommerce overview metrics (products, orders, categories, vendors)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/overview", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_customers(
        business_name: str | None = None,
        search: str | None = None,
        page: int = 1,
        limit: int = 20,
    ) -> dict[str, Any] | list[Any]:
        """List ecommerce customers for a store."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        tenant_id = tenant.get("id") or tenant.get("slug")
        return await api_request(
            "GET",
            f"/auth/customers/{tenant_id}",
            params={"search": search, "page": page, "limit": limit},
            **tenant_headers(tenant),
        )

    # -----------------------------------------------------------------------
    # Categories & Attribute Sets
    # -----------------------------------------------------------------------

    @mcp.tool()
    async def ecommerce_list_categories(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce categories for a store."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/categories", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_create_category(
        name: str,
        slug: str | None = None,
        description: str | None = None,
        parent_id: str | None = None,
        attribute_set_ids: list[str] | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Create a new ecommerce category (`POST /commerce/categories`), optionally linking `attribute_set_ids`."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        body: dict[str, Any] = {"name": name, "slug": slug or _slugify(name)}
        if description is not None:
            body["description"] = description
        if parent_id is not None:
            body["parentId"] = parent_id
        if attribute_set_ids is not None:
            body["attributeSetIds"] = attribute_set_ids
        return await api_request("POST", "/commerce/categories", json_body=body, **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_update_category(
        category_id: str,
        name: str | None = None,
        description: str | None = None,
        attribute_set_ids: list[str] | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Update an ecommerce category (`PUT /commerce/categories/{category_id}`), e.g. to link `attribute_set_ids`."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if description is not None:
            body["description"] = description
        if attribute_set_ids is not None:
            body["attributeSetIds"] = attribute_set_ids
        return await api_request("PUT", f"/commerce/categories/{category_id}", json_body=body, **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_delete_category(category_id: str, business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """Delete an ecommerce category by ID (`DELETE /commerce/categories/{category_id}`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("DELETE", f"/commerce/categories/{category_id}", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_attribute_sets(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List all ecommerce attribute sets configured in a store (`GET /commerce/attribute-sets`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/attribute-sets", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_create_attribute_set(
        name: str,
        attributes: list[dict[str, Any]],
        key: str | None = None,
        description: str | None = None,
        applies_to: str = "product",
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """
        Create a new ecommerce attribute set (`POST /commerce/attribute-sets`).
        Each item in `attributes` must have: `key` (str), `label` (str), `type` ('select'|'multiselect'|'text'|'number'|'boolean'), and optional `options` (list[str]), `required` (bool), `enabled` (bool).
        """
        tenant = await resolve_business(business_name, vertical="ecommerce")
        computed_key = key or re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")
        body: dict[str, Any] = {
            "name": name,
            "key": computed_key,
            "appliesTo": applies_to,
            "attributes": attributes,
            "vertical_bindings": ["commerce"],
        }
        if description is not None:
            body["description"] = description
        return await api_request("POST", "/commerce/attribute-sets", json_body=body, **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_update_attribute_set(
        attribute_set_id: str,
        attributes: list[dict[str, Any]] | None = None,
        name: str | None = None,
        description: str | None = None,
        applies_to: str | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """
        Update an existing ecommerce attribute set (`PUT /commerce/attribute-sets/{attribute_set_id}`), e.g. to add missing attributes like `color` or `size`.
        Pass the full updated `attributes` list (preserving existing ones + adding new ones).
        """
        tenant = await resolve_business(business_name, vertical="ecommerce")
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if description is not None:
            body["description"] = description
        if applies_to is not None:
            body["appliesTo"] = applies_to
        if attributes is not None:
            body["attributes"] = attributes
        return await api_request("PUT", f"/commerce/attribute-sets/{attribute_set_id}", json_body=body, **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_attribute_authoring_context(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """Get valid productTypes and attributeSets for creating/updating products in a store."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/attribute-sets/authoring-context", **tenant_headers(tenant))

    # -----------------------------------------------------------------------
    # Products
    # -----------------------------------------------------------------------

    @mcp.tool()
    async def ecommerce_list_products(
        business_name: str | None = None,
        search: str | None = None,
        category: str | None = None,
        status: str | None = None,
        page: int = 1,
        per_page: int = 20,
    ) -> dict[str, Any] | list[Any]:
        """List ecommerce products for a store."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request(
            "GET",
            "/commerce/products",
            params={
                "search": search,
                "category": category,
                "status": status,
                "page": page,
                "perPage": per_page,
            },
            **tenant_headers(tenant),
        )

    @mcp.tool()
    async def ecommerce_get_product(product_id: str, business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """Get a single ecommerce product by ID."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", f"/commerce/products/{product_id}", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_create_product(
        name: str,
        price: float,
        compare_at_price: float | None = None,
        slug: str | None = None,
        sku: str | None = None,
        description: str | None = None,
        status: str = "active",
        product_type: str | None = None,
        product_type_key: str | None = None,
        category_ids: list[str] | None = None,
        category_name: str | None = None,
        attribute_set_ids: list[str] | None = None,
        product_attributes: list[dict[str, Any]] | None = None,
        non_variant_attributes: dict[str, Any] | None = None,
        sizes: list[str] | None = None,
        colors: list[str] | None = None,
        stock_per_variant: int = 0,
        variants: list[dict[str, Any]] | None = None,
        image_urls: list[str] | None = None,
        tags: list[str] | None = None,
        auto_create_missing_category: bool = False,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """
        Create an ecommerce product matching the full kalp-admin schema (`POST /commerce/products`).

        REQUIRED WORKFLOW BEFORE CALLING:
        1. Call `ecommerce_list_categories` to check if the category exists. If missing, call `ecommerce_create_category` first (or pass `category_name` with `auto_create_missing_category=True`).
        2. Call `ecommerce_list_attribute_sets` (and `ecommerce_attribute_authoring_context`) to check if the store's attribute sets already define the needed attributes (e.g. `color`, `size`, `fabric`).
           - If no suitable attribute set exists, create one with `ecommerce_create_attribute_set`.
           - If an attribute set exists but is missing a needed attribute (e.g. `color` is missing or missing option values), update it first with `ecommerce_update_attribute_set` (and link it to the category via `ecommerce_update_category` if needed), then pass `attribute_set_ids`.
        3. Variant attributes (`sizes`, `colors`) generate `options` (`useForVariants=True`) + `variants[]` (`optionValues`, `attributeValues`). Non-variant attributes (`non_variant_attributes`, e.g. `{"fabric": "Cotton"}`) go into `options` (`useForVariants=False`) + `productAttributes[]`.
        4. Pass `image_urls` to populate `gallery`, `primaryImageId`, `images`, and variant `imageId`.
        """
        tenant = await resolve_business(business_name, vertical="ecommerce")
        hdrs = tenant_headers(tenant)
        computed_slug = slug or _slugify(name)

        resolved_cat_ids = list(category_ids or [])
        if not resolved_cat_ids and category_name and category_name.strip():
            cat_resp = await api_request("GET", "/commerce/categories", **hdrs)
            cats = (
                cat_resp.get("data") or cat_resp.get("categories") or []
                if isinstance(cat_resp, dict)
                else cat_resp
            )
            q = category_name.strip().lower()
            matched = [
                c
                for c in cats
                if str(c.get("name") or "").strip().lower() == q
                or str(c.get("slug") or "").strip().lower() == q
            ]
            if matched:
                cid = matched[0].get("id") or matched[0].get("_id")
                if cid:
                    resolved_cat_ids = [str(cid)]
            elif auto_create_missing_category:
                created_cat = await api_request(
                    "POST",
                    "/commerce/categories",
                    json_body={"name": category_name.strip(), "slug": _slugify(category_name)},
                    **hdrs,
                )
                cat_data = created_cat.get("data", created_cat) if isinstance(created_cat, dict) else {}
                cid = cat_data.get("id") or cat_data.get("_id")
                if cid:
                    resolved_cat_ids = [str(cid)]
            else:
                available_cats = [f"{c.get('name')} ({c.get('id') or c.get('_id')})" for c in cats[:15]]
                raise ValueError(
                    f"Category '{category_name}' not found. Create it first with `ecommerce_create_category` "
                    f"(or pass `auto_create_missing_category=True`). Existing categories: {', '.join(available_cats) or 'none'}"
                )

        clean_sizes = [str(s).strip() for s in (sizes or []) if str(s).strip()]
        clean_colors = [str(c).strip() for c in (colors or []) if str(c).strip()]
        has_variants = bool(variants or clean_sizes or clean_colors)
        effective_type = product_type or ("variant" if has_variants else "simple")

        gallery: list[dict[str, Any]] = []
        clean_urls = [str(u).strip() for u in (image_urls or []) if str(u).strip()]
        for idx, url in enumerate(clean_urls):
            gallery.append({"id": f"img-{idx + 1}", "url": url, "alt": name, "order": idx})
        primary_image_id = gallery[0]["id"] if gallery else None

        options: list[dict[str, Any]] = []
        if clean_sizes:
            options.append(
                {
                    "key": "size",
                    "label": "Size",
                    "values": clean_sizes,
                    "selectedValues": clean_sizes,
                    "useForVariants": True,
                }
            )
        if clean_colors:
            options.append(
                {
                    "key": "color",
                    "label": "Color",
                    "values": clean_colors,
                    "selectedValues": clean_colors,
                    "useForVariants": True,
                }
            )
        for attr_key, attr_val in (non_variant_attributes or {}).items():
            vals = attr_val if isinstance(attr_val, list) else [str(attr_val)]
            options.append(
                {
                    "key": str(attr_key),
                    "label": str(attr_key).replace("_", " ").title(),
                    "values": [str(v) for v in vals],
                    "selectedValues": [str(v) for v in vals],
                    "useForVariants": False,
                }
            )

        computed_product_attrs: list[dict[str, Any]] = list(product_attributes or [])
        existing_attr_keys = {str(a.get("attributeId")) for a in computed_product_attrs}
        for opt in options:
            if opt["key"] not in existing_attr_keys and opt.get("selectedValues"):
                sel = opt["selectedValues"]
                computed_product_attrs.append(
                    {"attributeId": opt["key"], "value": sel[0] if len(sel) == 1 else sel}
                )

        generated_variants: list[dict[str, Any]] = []
        if variants:
            generated_variants = list(variants)
        elif clean_sizes or clean_colors:
            base_sku = sku or computed_slug.upper()[:12]
            if clean_sizes and clean_colors:
                combos = [(sz, col) for sz in clean_sizes for col in clean_colors]
            elif clean_sizes:
                combos = [(sz, None) for sz in clean_sizes]
            else:
                combos = [(None, col) for col in clean_colors]

            for sz, col in combos:
                opt_vals: dict[str, str] = {}
                attr_vals: list[dict[str, Any]] = []
                title_parts: list[str] = []
                sku_parts: list[str] = [base_sku]
                if sz:
                    opt_vals["size"] = sz
                    attr_vals.append({"attributeId": "size", "value": sz})
                    title_parts.append(f"Size: {sz}")
                    sku_parts.append(re.sub(r"[^A-Z0-9]+", "", sz.upper()) or "SZ")
                if col:
                    opt_vals["color"] = col
                    attr_vals.append({"attributeId": "color", "value": col})
                    title_parts.append(f"Color: {col}")
                    sku_parts.append(re.sub(r"[^A-Z0-9]+", "", col.upper())[:4] or "COL")
                v_obj: dict[str, Any] = {
                    "title": " / ".join(title_parts),
                    "optionValues": opt_vals,
                    "attributeValues": attr_vals,
                    "sku": "-".join(sku_parts),
                    "price": price,
                    "compareAtPrice": compare_at_price,
                    "stock": stock_per_variant,
                    "currency": "INR",
                    "status": status,
                }
                if primary_image_id:
                    v_obj["imageId"] = primary_image_id
                generated_variants.append(v_obj)
        elif effective_type == "simple":
            v_obj = {
                "title": name,
                "sku": sku or computed_slug.upper()[:16],
                "price": price,
                "compareAtPrice": compare_at_price,
                "stock": stock_per_variant,
                "currency": "INR",
                "status": status,
            }
            if primary_image_id:
                v_obj["imageId"] = primary_image_id
            generated_variants = [v_obj]

        total_stock = sum(int(v.get("stock") or 0) for v in generated_variants)
        pricing: dict[str, Any] = {
            "price": price,
            "chargeTax": True,
            "trackQuantity": True,
            "stock": total_stock,
        }
        if compare_at_price is not None:
            pricing["compareAtPrice"] = compare_at_price

        body: dict[str, Any] = {
            "name": name,
            "slug": computed_slug,
            "status": status,
            "type": effective_type,
            "price": price,
            "pricing": pricing,
            "options": options if has_variants or non_variant_attributes else [],
            "productAttributes": computed_product_attrs,
        }
        if sku is not None:
            body["sku"] = sku
        if description is not None:
            body["description"] = description
        if product_type_key is not None:
            body["productTypeKey"] = product_type_key
        if resolved_cat_ids:
            body["categoryIds"] = resolved_cat_ids
            body["primaryCategoryId"] = resolved_cat_ids[0]
        if attribute_set_ids:
            body["attributeSetIds"] = attribute_set_ids
        if tags:
            body["tags"] = tags
        if gallery:
            body["gallery"] = gallery
            body["primaryImageId"] = primary_image_id
            body["images"] = clean_urls
        if generated_variants:
            body["variants"] = generated_variants

        return await api_request("POST", "/commerce/products", json_body=body, **hdrs)

    @mcp.tool()
    async def ecommerce_update_product(
        product_id: str,
        name: str | None = None,
        sku: str | None = None,
        price: float | None = None,
        compare_at_price: float | None = None,
        description: str | None = None,
        status: str | None = None,
        category_ids: list[str] | None = None,
        options: list[dict[str, Any]] | None = None,
        variants: list[dict[str, Any]] | None = None,
        tags: list[str] | None = None,
        source_hash: str | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Update an existing ecommerce product (name, sku, price, MRP, description, status, categories, options, variants, tags)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if sku is not None:
            body["sku"] = sku
        if description is not None:
            body["description"] = description
        if status is not None:
            body["status"] = status
        if category_ids is not None:
            body["categoryIds"] = category_ids
            if category_ids:
                body["primaryCategoryId"] = category_ids[0]
        if options is not None:
            body["options"] = options
        if variants is not None:
            body["variants"] = variants
        if tags is not None:
            body["tags"] = tags
        if source_hash is not None:
            body["sourceHash"] = source_hash
        if price is not None or compare_at_price is not None:
            pricing: dict[str, Any] = {}
            if price is not None:
                body["price"] = price
                pricing["price"] = price
            if compare_at_price is not None:
                pricing["compareAtPrice"] = compare_at_price
            body["pricing"] = pricing
        return await api_request("PUT", f"/commerce/products/{product_id}", json_body=body, **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_delete_product(product_id: str, business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """Delete an ecommerce product by ID."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("DELETE", f"/commerce/products/{product_id}", **tenant_headers(tenant))

    # -----------------------------------------------------------------------
    # Brands, Collections, Coupons & Reviews
    # -----------------------------------------------------------------------

    @mcp.tool()
    async def ecommerce_list_brands(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce brands for a store."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/brands", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_create_brand(
        name: str,
        slug: str | None = None,
        description: str | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Create a new ecommerce brand (`POST /commerce/brands`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        body: dict[str, Any] = {"name": name, "slug": slug or _slugify(name)}
        if description is not None:
            body["description"] = description
        return await api_request("POST", "/commerce/brands", json_body=body, **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_collections(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce collections for a store."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/collections", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_create_collection(
        name: str,
        slug: str | None = None,
        description: str | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Create a new ecommerce collection (`POST /commerce/collections`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        body: dict[str, Any] = {"name": name, "slug": slug or _slugify(name)}
        if description is not None:
            body["description"] = description
        return await api_request("POST", "/commerce/collections", json_body=body, **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_coupons(
        business_name: str | None = None,
        search: str | None = None,
        status: str | None = None,
        page: int = 1,
    ) -> dict[str, Any] | list[Any]:
        """List ecommerce coupons for a store."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request(
            "GET",
            "/commerce/coupons",
            params={"search": search, "status": status, "page": page},
            **tenant_headers(tenant),
        )

    @mcp.tool()
    async def ecommerce_create_coupon(
        code: str,
        discount_type: str,
        discount_value: float,
        description: str | None = None,
        minimum_subtotal_minor: int = 0,
        maximum_discount_minor: int | None = None,
        currency: str = "INR",
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Create a new ecommerce coupon (`POST /commerce/coupons`). `discount_type` must be 'fixed', 'percent', 'percentage', or 'free_shipping'."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        body: dict[str, Any] = {
            "code": code.strip().upper(),
            "discount_type": discount_type,
            "discount_value": discount_value,
            "minimum_subtotal_minor": minimum_subtotal_minor,
            "currency": currency,
        }
        if description is not None:
            body["description"] = description
        if maximum_discount_minor is not None:
            body["maximum_discount_minor"] = maximum_discount_minor
        return await api_request("POST", "/commerce/coupons", json_body=body, **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_delete_coupon(coupon_id: str, business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """Delete an ecommerce coupon by ID (`DELETE /commerce/coupons/{coupon_id}`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("DELETE", f"/commerce/coupons/{coupon_id}", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_reviews(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List product reviews for a store (`GET /commerce/reviews`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/reviews", **tenant_headers(tenant))

    # -----------------------------------------------------------------------
    # Orders, Fulfillment, Shipments, Returns, Invoices, Payments & Refunds
    # -----------------------------------------------------------------------

    @mcp.tool()
    async def ecommerce_list_orders(
        business_name: str | None = None,
        search: str | None = None,
        status: str | None = None,
        payment_status: str | None = None,
        fulfillment_status: str | None = None,
        page: int = 1,
        per_page: int = 20,
    ) -> dict[str, Any] | list[Any]:
        """List ecommerce orders for a store."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request(
            "GET",
            "/commerce/orders",
            params={
                "search": search,
                "status": status,
                "payment_status": payment_status,
                "fulfillment_status": fulfillment_status,
                "page": page,
                "perPage": per_page,
            },
            **tenant_headers(tenant),
        )

    @mcp.tool()
    async def ecommerce_get_order(order_id: str, business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """Get full details for a single ecommerce order (`GET /commerce/orders/{order_id}`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", f"/commerce/orders/{order_id}", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_update_order_status(
        order_id: str,
        status: str,
        note: str | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Update an ecommerce order's status (`PATCH /commerce/orders/{order_id}/status`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        body: dict[str, Any] = {"status": status}
        if note is not None:
            body["note"] = note
        return await api_request("PATCH", f"/commerce/orders/{order_id}/status", json_body=body, **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_cancel_order(
        order_id: str,
        reason: str = "Cancelled by operator",
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Cancel an ecommerce order (`POST /commerce/orders/{order_id}/cancel`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request(
            "POST",
            f"/commerce/orders/{order_id}/cancel",
            json_body={"reason": reason},
            **tenant_headers(tenant),
        )

    @mcp.tool()
    async def ecommerce_issue_order_invoice(order_id: str, business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """Issue an invoice for an ecommerce order (`POST /commerce/orders/{order_id}/issue-invoice`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("POST", f"/commerce/orders/{order_id}/issue-invoice", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_invoices(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce invoices (`GET /commerce/invoices`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/invoices", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_fulfillments(
        order_id: str | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """List ecommerce fulfillments (`GET /commerce/fulfillments`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request(
            "GET",
            "/commerce/fulfillments",
            params={"order_id": order_id},
            **tenant_headers(tenant),
        )

    @mcp.tool()
    async def ecommerce_update_fulfillment_status(
        fulfillment_id: str,
        status: str,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Update fulfillment status ('pending_pick', 'packed', 'shipped', 'delivered', 'cancelled')."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request(
            "PATCH",
            f"/commerce/fulfillments/{fulfillment_id}/status",
            json_body={"status": status},
            **tenant_headers(tenant),
        )

    @mcp.tool()
    async def ecommerce_list_shipments(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce shipments (`GET /commerce/shipments`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/shipments", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_returns(
        order_id: str | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """List ecommerce returns (`GET /commerce/returns`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request(
            "GET",
            "/commerce/returns",
            params={"order_id": order_id},
            **tenant_headers(tenant),
        )

    @mcp.tool()
    async def ecommerce_list_payments(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce payments (`GET /commerce/payments`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/payments", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_refunds(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce refunds (`GET /commerce/refunds`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/refunds", **tenant_headers(tenant))

    # -----------------------------------------------------------------------
    # Inventory, Warehouses, Vendors & Tax Profiles
    # -----------------------------------------------------------------------

    @mcp.tool()
    async def ecommerce_list_warehouses(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce warehouses (`GET /commerce/warehouses`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/warehouses", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_adjust_stock(
        warehouse_id: str,
        variant_id: str,
        quantity_delta: int,
        notes: str | None = None,
        business_name: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Adjust variant stock in a warehouse (`POST /commerce/warehouses/{warehouse_id}/stock-adjustments`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        body: dict[str, Any] = {"variant_id": variant_id, "quantity_delta": quantity_delta}
        if notes is not None:
            body["notes"] = notes
        return await api_request(
            "POST",
            f"/commerce/warehouses/{warehouse_id}/stock-adjustments",
            json_body=body,
            **tenant_headers(tenant),
        )

    @mcp.tool()
    async def ecommerce_list_stock_levels(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce stock levels (`GET /commerce/stock-levels`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/stock-levels", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_vendors(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce vendors (`GET /commerce/vendors`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/vendors", **tenant_headers(tenant))

    @mcp.tool()
    async def ecommerce_list_tax_profiles(business_name: str | None = None) -> dict[str, Any] | list[Any]:
        """List ecommerce tax profiles (`GET /commerce/tax-profiles`)."""
        tenant = await resolve_business(business_name, vertical="ecommerce")
        return await api_request("GET", "/commerce/tax-profiles", **tenant_headers(tenant))
