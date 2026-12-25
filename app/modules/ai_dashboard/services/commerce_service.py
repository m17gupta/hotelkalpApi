from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from app.modules.ai_dashboard.core.config import settings
from app.modules.ai_dashboard.repositories.connection_repo import connection_manager
from app.modules.ai_dashboard.utils.bson import BsonConverter


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")


def _normalize_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    output: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text:
            output.append(text)
    return output


def _normalize_gallery(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if isinstance(item, str):
            url = item.strip()
            if not url:
                continue
            rows.append(
                {
                    "id": f"gallery-{index + 1}-{ObjectId()}",
                    "url": url,
                    "alt": "",
                    "order": index,
                }
            )
            continue

        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        item_id = str(item.get("id") or "").strip() or f"gallery-{index + 1}-{ObjectId()}"
        rows.append(
            {
                "id": item_id,
                "url": url,
                "alt": str(item.get("alt") or ""),
                "order": int(item.get("order") if isinstance(item.get("order"), (int, float)) else index),
            }
        )
    rows.sort(key=lambda entry: int(entry.get("order") or 0))
    for index, row in enumerate(rows):
        row["order"] = index
    return rows


def _id_query(value: str) -> dict[str, Any]:
    raw = str(value or "").strip()
    if not raw:
        raise HTTPException(status_code=422, detail="id is required")
    clauses: list[dict[str, Any]] = [{"_id": raw}]
    if ObjectId.is_valid(raw):
        clauses.append({"_id": ObjectId(raw)})
    return {"$or": clauses} if len(clauses) > 1 else clauses[0]


def _to_price(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return float(default)


class CommerceService:
    def __init__(self):
        self._client: AsyncIOMotorClient = connection_manager.get_client(settings.MONGODB_URI)

    def _tenant_db(self, tenant_id: str) -> AsyncIOMotorDatabase:
        return self._client[tenant_id]

    async def _variant_collections(self, db: AsyncIOMotorDatabase) -> list[str]:
        names = set(await db.list_collection_names())
        output: list[str] = []
        if "variants" in names:
            output.append("variants")
        if "product_variants" in names:
            output.append("product_variants")
        if not output:
            output.append("variants")
        return output

    async def _variant_metrics(
        self,
        *,
        db: AsyncIOMotorDatabase,
        product_ids: list[str],
    ) -> dict[str, dict[str, int]]:
        if not product_ids:
            return {}

        object_ids = [ObjectId(item_id) for item_id in product_ids if ObjectId.is_valid(item_id)]
        metrics: dict[str, dict[str, int]] = {}

        for collection_name in await self._variant_collections(db):
            query_or: list[dict[str, Any]] = [
                {"productId": {"$in": product_ids}},
                {"product_id": {"$in": product_ids}},
            ]
            if object_ids:
                query_or.extend(
                    [
                        {"productId": {"$in": object_ids}},
                        {"product_id": {"$in": object_ids}},
                    ]
                )

            rows = await db[collection_name].find(
                {"$or": query_or},
                {"productId": 1, "product_id": 1, "stock": 1, "qty": 1},
            ).to_list(length=100000)
            for row in rows:
                product_ref = row.get("productId", row.get("product_id"))
                if product_ref is None:
                    continue
                key = str(product_ref)
                entry = metrics.setdefault(key, {"variant_count": 0, "total_stock": 0})
                entry["variant_count"] += 1
                try:
                    entry["total_stock"] += int(row.get("stock") or row.get("qty") or 0)
                except Exception:
                    pass

        return metrics

    @staticmethod
    def _resolve_primary_image(row: dict[str, Any]) -> str:
        gallery = row.get("gallery")
        if isinstance(gallery, list):
            primary_id = str(row.get("primaryImageId") or "").strip()
            if primary_id:
                for item in gallery:
                    if isinstance(item, dict) and str(item.get("id") or "").strip() == primary_id:
                        url = str(item.get("url") or "").strip()
                        if url:
                            return url
            if gallery and isinstance(gallery[0], dict):
                url = str(gallery[0].get("url") or "").strip()
                if url:
                    return url

        images = row.get("images")
        if isinstance(images, list) and images:
            return str(images[0] or "").strip()
        return ""

    async def list_products(
        self,
        *,
        tenant_id: str,
        q: str | None = None,
        category: str | None = None,
        status: str | None = None,
        limit: int = 100,
        skip: int = 0,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)

        clauses: list[dict[str, Any]] = []
        if q:
            clauses.append(
                {
                    "$or": [
                        {"name": {"$regex": q, "$options": "i"}},
                        {"sku": {"$regex": q, "$options": "i"}},
                        {"description": {"$regex": q, "$options": "i"}},
                    ]
                }
            )
        if status:
            clauses.append({"status": str(status).strip().lower()})
        if category:
            category_values: list[Any] = [category]
            if ObjectId.is_valid(category):
                category_values.append(ObjectId(category))
            clauses.append(
                {
                    "$or": [
                        {"categoryIds": {"$in": category_values}},
                        {"categories": {"$in": category_values}},
                        {"allcategories": {"$in": category_values}},
                    ]
                }
            )

        if not clauses:
            query: dict[str, Any] = {}
        elif len(clauses) == 1:
            query = clauses[0]
        else:
            query = {"$and": clauses}

        rows = (
            await db["products"]
            .find(query)
            .sort([("createdAt", -1), ("created_at", -1), ("_id", -1)])
            .skip(skip)
            .limit(limit)
            .to_list(length=limit)
        )
        total = await db["products"].count_documents(query)

        product_ids = [str(item.get("_id")) for item in rows if item.get("_id") is not None]
        metrics = await self._variant_metrics(db=db, product_ids=product_ids)

        items: list[dict[str, Any]] = []
        for item in rows:
            row = BsonConverter.convert(item)
            product_id = str(row.get("_id") or "")
            metric = metrics.get(product_id, {})
            row["variantCount"] = int(metric.get("variant_count") or 0)
            row["totalStock"] = int(metric.get("total_stock") or row.get("stock") or 0)
            row["primaryImage"] = self._resolve_primary_image(row)
            if not row.get("categoryIds"):
                row["categoryIds"] = _normalize_string_list(row.get("categories")) or _normalize_string_list(
                    row.get("allcategories")
                )
            items.append(row)

        return {
            "tenant_id": tenant_id,
            "items": items,
            "count": len(items),
            "total": int(total),
            "limit": limit,
            "skip": skip,
        }

    async def get_product(self, *, tenant_id: str, product_id: str) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        product = await db["products"].find_one(_id_query(product_id))
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")

        row = BsonConverter.convert(product)
        product_id_value = str(row.get("_id") or product_id)
        variants = await self._load_variants_for_product(db=db, product_id=product_id_value)
        row["variants"] = variants
        row["variantCount"] = len(variants)
        row["totalStock"] = sum(int(item.get("stock") or item.get("qty") or 0) for item in variants if isinstance(item, dict))
        row["primaryImage"] = self._resolve_primary_image(row)
        return row

    async def _load_variants_for_product(
        self,
        *,
        db: AsyncIOMotorDatabase,
        product_id: str,
    ) -> list[dict[str, Any]]:
        refs: list[Any] = [product_id]
        if ObjectId.is_valid(product_id):
            refs.append(ObjectId(product_id))

        variants: list[dict[str, Any]] = []
        for collection_name in await self._variant_collections(db):
            rows = await db[collection_name].find(
                {"$or": [{"productId": {"$in": refs}}, {"product_id": {"$in": refs}}]}
            ).to_list(length=100000)
            for row in rows:
                normalized = BsonConverter.convert(row)
                normalized["_source_collection"] = collection_name
                variants.append(normalized)

        variants.sort(key=lambda item: str(item.get("createdAt") or item.get("created_at") or ""))
        return variants

    async def _replace_variants(
        self,
        *,
        db: AsyncIOMotorDatabase,
        product_id: str,
        sku: str,
        fallback_price: float,
        variants: list[Any],
        requested_by: str,
    ) -> int:
        refs: list[Any] = [product_id]
        if ObjectId.is_valid(product_id):
            refs.append(ObjectId(product_id))

        for collection_name in await self._variant_collections(db):
            await db[collection_name].delete_many(
                {"$or": [{"productId": {"$in": refs}}, {"product_id": {"$in": refs}}]}
            )

        normalized_rows: list[dict[str, Any]] = []
        for item in variants:
            if not isinstance(item, dict):
                continue
            normalized_rows.append(
                {
                    "productId": product_id,
                    "sku": str(item.get("sku") or f"{sku}-{ObjectId()}").strip(),
                    "title": str(item.get("title") or ""),
                    "price": _to_price(item.get("price"), fallback_price),
                    "stock": int(item.get("stock") or 0),
                    "compareAtPrice": _to_price(item.get("compareAtPrice"), 0),
                    "cost": _to_price(item.get("cost"), 0),
                    "optionValues": item.get("optionValues") if isinstance(item.get("optionValues"), dict) else {},
                    "imageId": str(item.get("imageId") or ""),
                    "status": str(item.get("status") or "active"),
                    "createdAt": _now(),
                    "createdBy": requested_by,
                }
            )

        if normalized_rows:
            await db["variants"].insert_many(normalized_rows)

        return len(normalized_rows)

    async def create_product(
        self,
        *,
        tenant_id: str,
        payload: dict[str, Any],
        requested_by: str,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        name = str(payload.get("name") or "").strip()
        sku = str(payload.get("sku") or "").strip()
        if not name or not sku:
            raise HTTPException(status_code=422, detail="name and sku are required")

        pricing = payload.get("pricing") if isinstance(payload.get("pricing"), dict) else {}
        price = _to_price(pricing.get("price", payload.get("price", 0)), 0.0)
        gallery = _normalize_gallery(payload.get("gallery"))
        images = [row["url"] for row in gallery] if gallery else _normalize_string_list(payload.get("images"))
        primary_image_id = str(payload.get("primaryImageId") or "").strip() or (gallery[0]["id"] if gallery else "")

        document = {
            "name": name,
            "sku": sku,
            "price": price,
            "description": str(payload.get("description") or ""),
            "status": str(payload.get("status") or "draft").strip().lower(),
            "categoryIds": _normalize_string_list(payload.get("categoryIds") or payload.get("categories")),
            "attributeSetId": payload.get("attributeSetId"),
            "businessType": str(payload.get("businessType") or ""),
            "pricing": pricing or {
                "price": price,
                "compareAtPrice": 0,
                "costPerItem": 0,
                "chargeTax": True,
                "trackQuantity": True,
            },
            "options": payload.get("options") if isinstance(payload.get("options"), list) else [],
            "sourceRefs": _normalize_string_list(payload.get("sourceRefs")),
            "relatedProductIds": _normalize_string_list(payload.get("relatedProductIds")),
            "gallery": gallery,
            "primaryImageId": primary_image_id,
            "images": images,
            "createdAt": _now(),
            "updatedAt": _now(),
            "createdBy": requested_by,
            "updatedBy": requested_by,
        }

        insert_result = await db["products"].insert_one(document)
        created_id = str(insert_result.inserted_id)

        variants = payload.get("variants")
        if isinstance(variants, list):
            await self._replace_variants(
                db=db,
                product_id=created_id,
                sku=sku,
                fallback_price=price,
                variants=variants,
                requested_by=requested_by,
            )

        return await self.get_product(tenant_id=tenant_id, product_id=created_id)

    async def update_product(
        self,
        *,
        tenant_id: str,
        product_id: str,
        payload: dict[str, Any],
        requested_by: str,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        existing = await db["products"].find_one(_id_query(product_id))
        if not existing:
            raise HTTPException(status_code=404, detail="Product not found")

        update: dict[str, Any] = {
            "updatedAt": _now(),
            "updatedBy": requested_by,
        }

        if "name" in payload:
            update["name"] = str(payload.get("name") or "").strip()
        if "sku" in payload:
            update["sku"] = str(payload.get("sku") or "").strip()
        if "description" in payload:
            update["description"] = str(payload.get("description") or "")
        if "status" in payload:
            update["status"] = str(payload.get("status") or "draft").strip().lower()
        if "categoryIds" in payload or "categories" in payload:
            update["categoryIds"] = _normalize_string_list(payload.get("categoryIds") or payload.get("categories"))
        if "attributeSetId" in payload:
            update["attributeSetId"] = payload.get("attributeSetId")
        if "businessType" in payload:
            update["businessType"] = str(payload.get("businessType") or "")
        if "sourceRefs" in payload:
            update["sourceRefs"] = _normalize_string_list(payload.get("sourceRefs"))
        if "relatedProductIds" in payload:
            update["relatedProductIds"] = _normalize_string_list(payload.get("relatedProductIds"))
        if "options" in payload:
            update["options"] = payload.get("options") if isinstance(payload.get("options"), list) else []

        if "pricing" in payload:
            pricing = payload.get("pricing") if isinstance(payload.get("pricing"), dict) else {}
            update["pricing"] = pricing
            if isinstance(pricing, dict) and "price" in pricing:
                update["price"] = _to_price(pricing.get("price"), _to_price(existing.get("price"), 0.0))
        elif "price" in payload:
            update["price"] = _to_price(payload.get("price"), _to_price(existing.get("price"), 0.0))

        if "gallery" in payload:
            gallery = _normalize_gallery(payload.get("gallery"))
            update["gallery"] = gallery
            update["images"] = [row["url"] for row in gallery]
            if "primaryImageId" in payload:
                update["primaryImageId"] = str(payload.get("primaryImageId") or "")
            else:
                update["primaryImageId"] = gallery[0]["id"] if gallery else ""
        elif "images" in payload:
            update["images"] = _normalize_string_list(payload.get("images"))

        if "primaryImageId" in payload:
            update["primaryImageId"] = str(payload.get("primaryImageId") or "")

        await db["products"].update_one(_id_query(product_id), {"$set": update})

        if "variants" in payload and isinstance(payload.get("variants"), list):
            fallback_price = _to_price(update.get("price"), _to_price(existing.get("price"), 0.0))
            await self._replace_variants(
                db=db,
                product_id=product_id,
                sku=str(update.get("sku") or existing.get("sku") or "SKU"),
                fallback_price=fallback_price,
                variants=payload.get("variants") or [],
                requested_by=requested_by,
            )

        return await self.get_product(tenant_id=tenant_id, product_id=product_id)

    async def delete_product(self, *, tenant_id: str, product_id: str) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        result = await db["products"].delete_one(_id_query(product_id))
        if result.deleted_count <= 0:
            raise HTTPException(status_code=404, detail="Product not found")

        refs: list[Any] = [product_id]
        if ObjectId.is_valid(product_id):
            refs.append(ObjectId(product_id))

        variant_deleted = 0
        for collection_name in await self._variant_collections(db):
            deleted = await db[collection_name].delete_many(
                {"$or": [{"productId": {"$in": refs}}, {"product_id": {"$in": refs}}]}
            )
            variant_deleted += int(deleted.deleted_count or 0)

        return {
            "deleted": True,
            "product_id": product_id,
            "product_deleted": int(result.deleted_count or 0),
            "variants_deleted": variant_deleted,
        }

    async def _bootstrap_categories_from_legacy(self, *, db: AsyncIOMotorDatabase) -> None:
        names = set(await db.list_collection_names())
        if "categories" not in names:
            try:
                await db.create_collection("categories")
            except Exception:
                # Collection might be created in parallel by another request.
                pass
            names = set(await db.list_collection_names())

        existing_count = await db["categories"].count_documents({}, limit=1)
        if existing_count > 0 or "product_categories" not in names:
            return

        legacy_rows = await db["product_categories"].find({}).limit(2000).to_list(length=2000)
        if not legacy_rows:
            return

        now = _now()
        prepared: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()
        for row in legacy_rows:
            name = str(
                row.get("name")
                or row.get("title")
                or row.get("category")
                or row.get("label")
                or ""
            ).strip()
            if not name:
                continue
            slug = _slugify(str(row.get("slug") or name))
            if not slug:
                continue
            dedupe_key = ("product", slug)
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            prepared.append(
                {
                    "name": name,
                    "slug": slug,
                    "type": "product",
                    "description": str(row.get("description") or ""),
                    "parentId": str(row.get("parentId") or row.get("parent_id") or "") or None,
                    "status": str(row.get("status") or "active"),
                    "image": str(row.get("image") or row.get("thumbnail") or ""),
                    "templateKey": str(row.get("templateKey") or "product-category-default"),
                    "page": row.get("page") if isinstance(row.get("page"), dict) else {},
                    "legacy_ref_id": str(row.get("_id") or ""),
                    "createdAt": now,
                    "updatedAt": now,
                    "createdBy": "legacy-seed",
                    "updatedBy": "legacy-seed",
                }
            )
        if prepared:
            await db["categories"].insert_many(prepared)

    async def _category_product_counts(self, *, db: AsyncIOMotorDatabase) -> dict[str, int]:
        rows = await db["products"].find(
            {},
            {"categoryIds": 1, "categories": 1, "allcategories": 1},
        ).to_list(length=100000)
        counts: dict[str, int] = {}
        for row in rows:
            refs: list[str] = []
            refs.extend(_normalize_string_list(row.get("categoryIds")))
            refs.extend(_normalize_string_list(row.get("categories")))
            refs.extend(_normalize_string_list(row.get("allcategories")))
            normalized = {_slugify(item) for item in refs if item}
            for token in normalized:
                if not token:
                    continue
                counts[token] = int(counts.get(token) or 0) + 1
        return counts

    async def list_categories(
        self,
        *,
        tenant_id: str,
        q: str | None = None,
        category_type: str | None = None,
        include_counts: bool = True,
        limit: int = 200,
        skip: int = 0,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        await self._bootstrap_categories_from_legacy(db=db)

        query: dict[str, Any] = {}
        if category_type:
            query["type"] = str(category_type).strip().lower()
        if q:
            query["$or"] = [
                {"name": {"$regex": q, "$options": "i"}},
                {"slug": {"$regex": q, "$options": "i"}},
                {"description": {"$regex": q, "$options": "i"}},
            ]

        rows = (
            await db["categories"]
            .find(query)
            .sort([("name", 1), ("createdAt", -1)])
            .skip(skip)
            .limit(limit)
            .to_list(length=limit)
        )
        total = await db["categories"].count_documents(query)

        product_counts = await self._category_product_counts(db=db) if include_counts else {}
        items: list[dict[str, Any]] = []
        for row in rows:
            item = BsonConverter.convert(row)
            slug = _slugify(str(item.get("slug") or item.get("name") or ""))
            count = int(product_counts.get(slug) or 0)
            if include_counts:
                item["entityCount"] = count
                item["entityCounts"] = {
                    "product": count,
                    "blog": 0,
                    "portfolio": 0,
                    "total": count,
                }
            items.append(item)

        return {
            "tenant_id": tenant_id,
            "items": items,
            "count": len(items),
            "total": int(total),
            "limit": limit,
            "skip": skip,
        }

    @staticmethod
    def _normalize_page_payload(payload: Any, fallback_name: str, fallback_type: str) -> dict[str, Any]:
        source = payload if isinstance(payload, dict) else {}
        seo_raw = source.get("seo") if isinstance(source.get("seo"), dict) else {}
        title = str(source.get("title") or "").strip() or fallback_name
        return {
            "title": title,
            "content": str(source.get("content") or ""),
            "bannerImage": str(source.get("bannerImage") or ""),
            "gallery": _normalize_gallery(source.get("gallery")),
            "templateKey": str(source.get("templateKey") or f"{fallback_type}-category-default"),
            "status": str(source.get("status") or "draft"),
            "seo": {
                "metaTitle": str(seo_raw.get("metaTitle") or title),
                "metaDescription": str(seo_raw.get("metaDescription") or ""),
            },
        }

    async def create_category(
        self,
        *,
        tenant_id: str,
        payload: dict[str, Any],
        requested_by: str,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        await self._bootstrap_categories_from_legacy(db=db)

        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name is required")

        category_type = str(payload.get("type") or "product").strip().lower()
        slug = _slugify(str(payload.get("slug") or name))
        if not slug:
            raise HTTPException(status_code=422, detail="slug could not be resolved")

        duplicate = await db["categories"].find_one({"slug": slug, "type": category_type})
        if duplicate:
            raise HTTPException(
                status_code=409,
                detail=f'Category slug "{slug}" already exists for type "{category_type}"',
            )

        document = {
            "name": name,
            "slug": slug,
            "type": category_type,
            "parentId": str(payload.get("parentId") or "").strip() or None,
            "description": str(payload.get("description") or ""),
            "status": str(payload.get("status") or "active"),
            "image": str(payload.get("image") or ""),
            "templateKey": str(payload.get("templateKey") or f"{category_type}-category-default"),
            "page": self._normalize_page_payload(payload.get("page"), name, category_type),
            "createdAt": _now(),
            "updatedAt": _now(),
            "createdBy": requested_by,
            "updatedBy": requested_by,
        }
        result = await db["categories"].insert_one(document)
        row = await db["categories"].find_one({"_id": result.inserted_id})
        return BsonConverter.convert(row or document)

    async def update_category(
        self,
        *,
        tenant_id: str,
        category_id: str,
        payload: dict[str, Any],
        requested_by: str,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        await self._bootstrap_categories_from_legacy(db=db)

        existing = await db["categories"].find_one(_id_query(category_id))
        if not existing:
            raise HTTPException(status_code=404, detail="Category not found")

        update: dict[str, Any] = {
            "updatedAt": _now(),
            "updatedBy": requested_by,
        }
        if "name" in payload:
            update["name"] = str(payload.get("name") or "").strip()
        if "slug" in payload:
            update["slug"] = _slugify(str(payload.get("slug") or payload.get("name") or existing.get("name") or ""))
        if "type" in payload:
            update["type"] = str(payload.get("type") or existing.get("type") or "product").strip().lower()
        if "description" in payload:
            update["description"] = str(payload.get("description") or "")
        if "parentId" in payload:
            update["parentId"] = str(payload.get("parentId") or "").strip() or None
        if "status" in payload:
            update["status"] = str(payload.get("status") or "active")
        if "image" in payload:
            update["image"] = str(payload.get("image") or "")
        if "templateKey" in payload:
            update["templateKey"] = str(payload.get("templateKey") or "")
        if "page" in payload:
            base_page = existing.get("page") if isinstance(existing.get("page"), dict) else {}
            page_patch = self._normalize_page_payload(
                payload.get("page"),
                str(update.get("name") or existing.get("name") or "Category"),
                str(update.get("type") or existing.get("type") or "product"),
            )
            merged_page = {**base_page, **page_patch}
            if isinstance(base_page.get("seo"), dict) and isinstance(page_patch.get("seo"), dict):
                merged_page["seo"] = {**base_page.get("seo"), **page_patch.get("seo")}
            update["page"] = merged_page

        await db["categories"].update_one(_id_query(category_id), {"$set": update})
        row = await db["categories"].find_one(_id_query(category_id))
        return BsonConverter.convert(row or {})

    async def delete_category(self, *, tenant_id: str, category_id: str) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        await self._bootstrap_categories_from_legacy(db=db)

        result = await db["categories"].delete_one(_id_query(category_id))
        if result.deleted_count <= 0:
            raise HTTPException(status_code=404, detail="Category not found")
        return {
            "deleted": True,
            "category_id": category_id,
            "count": int(result.deleted_count or 0),
        }

    async def list_orders(
        self,
        *,
        tenant_id: str,
        q: str | None = None,
        status: str | None = None,
        limit: int = 100,
        skip: int = 0,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        query: dict[str, Any] = {}
        if status:
            query["status"] = str(status).strip().lower()
        if q:
            query["$or"] = [
                {"orderNumber": {"$regex": q, "$options": "i"}},
                {"customer.name": {"$regex": q, "$options": "i"}},
                {"customer.email": {"$regex": q, "$options": "i"}},
            ]

        rows = (
            await db["orders"]
            .find(query)
            .sort([("createdAt", -1), ("created_at", -1), ("_id", -1)])
            .skip(skip)
            .limit(limit)
            .to_list(length=limit)
        )
        total = await db["orders"].count_documents(query)
        items = [BsonConverter.convert(item) for item in rows]
        return {
            "tenant_id": tenant_id,
            "items": items,
            "count": len(items),
            "total": int(total),
            "limit": limit,
            "skip": skip,
        }

    async def create_order(
        self,
        *,
        tenant_id: str,
        payload: dict[str, Any],
        requested_by: str,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)

        order_id = str(payload.get("order_id") or payload.get("orderId") or "").strip()
        if order_id:
            return await self.update_order(
                tenant_id=tenant_id,
                order_id=order_id,
                payload=payload,
                requested_by=requested_by,
            )

        order_number = str(payload.get("order_number") or payload.get("orderNumber") or "").strip()
        if not order_number:
            order_number = f"ORD-{ObjectId()}"

        customer = payload.get("customer") if isinstance(payload.get("customer"), dict) else {}
        items = payload.get("items") if isinstance(payload.get("items"), list) else []
        total = _to_price(payload.get("total"), 0.0)

        document = {
            "orderNumber": order_number,
            "status": str(payload.get("status") or "pending").strip().lower(),
            "paymentStatus": str(payload.get("paymentStatus") or payload.get("payment_status") or "awaiting"),
            "currency": str(payload.get("currency") or "USD"),
            "customer": {
                "name": str(customer.get("name") or payload.get("customer_name") or ""),
                "email": str(customer.get("email") or payload.get("customer_email") or ""),
                "phone": str(customer.get("phone") or payload.get("customer_phone") or ""),
            },
            "items": items,
            "subtotal": _to_price(payload.get("subtotal"), total),
            "tax": _to_price(payload.get("tax"), 0.0),
            "shipping": _to_price(payload.get("shipping"), 0.0),
            "discount": _to_price(payload.get("discount"), 0.0),
            "total": total,
            "notes": str(payload.get("notes") or ""),
            "shippingAddress": payload.get("shippingAddress") if isinstance(payload.get("shippingAddress"), dict) else {},
            "createdAt": _now(),
            "updatedAt": _now(),
            "createdBy": requested_by,
            "updatedBy": requested_by,
        }
        result = await db["orders"].insert_one(document)
        row = await db["orders"].find_one({"_id": result.inserted_id})
        return BsonConverter.convert(row or document)

    async def update_order(
        self,
        *,
        tenant_id: str,
        order_id: str,
        payload: dict[str, Any],
        requested_by: str,
    ) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        existing = await db["orders"].find_one(_id_query(order_id))
        if not existing:
            raise HTTPException(status_code=404, detail="Order not found")

        update: dict[str, Any] = {
            "updatedAt": _now(),
            "updatedBy": requested_by,
        }
        if "status" in payload:
            update["status"] = str(payload.get("status") or existing.get("status") or "pending").strip().lower()
        if "paymentStatus" in payload or "payment_status" in payload:
            update["paymentStatus"] = str(
                payload.get("paymentStatus") or payload.get("payment_status") or existing.get("paymentStatus") or "awaiting"
            )
        if "notes" in payload:
            update["notes"] = str(payload.get("notes") or "")
        if "shippingAddress" in payload and isinstance(payload.get("shippingAddress"), dict):
            update["shippingAddress"] = payload.get("shippingAddress")
        if "items" in payload and isinstance(payload.get("items"), list):
            update["items"] = payload.get("items")
        if "total" in payload:
            update["total"] = _to_price(payload.get("total"), _to_price(existing.get("total"), 0.0))
        if "customer" in payload and isinstance(payload.get("customer"), dict):
            update["customer"] = payload.get("customer")

        await db["orders"].update_one(_id_query(order_id), {"$set": update})
        row = await db["orders"].find_one(_id_query(order_id))
        return BsonConverter.convert(row or {})

    async def delete_order(self, *, tenant_id: str, order_id: str) -> dict[str, Any]:
        db = self._tenant_db(tenant_id)
        result = await db["orders"].delete_one(_id_query(order_id))
        if result.deleted_count <= 0:
            raise HTTPException(status_code=404, detail="Order not found")
        return {
            "deleted": True,
            "order_id": order_id,
            "count": int(result.deleted_count or 0),
        }


_commerce_service: CommerceService | None = None


def get_commerce_service() -> CommerceService:
    global _commerce_service
    if _commerce_service is None:
        _commerce_service = CommerceService()
    return _commerce_service
