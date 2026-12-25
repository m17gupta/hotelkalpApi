import asyncio
from typing import Any
import re
from bson import ObjectId
from sqlalchemy.orm import Session

from app.repositories.base import MongoRepository
from app.models.commerce.products import CommerceProduct, CommerceVariant


async def _attach_product_media(repo, products):
    ids = set()
    for product in products:
        ids.update(str(item.get('id') or item.get('mediaId')) for item in product.get('gallery', []) if isinstance(item, dict) and (item.get('id') or item.get('mediaId')))
        if product.get('primaryImageId'): ids.add(str(product['primaryImageId']))
        ids.update(str(row['imageId']) for row in product.get('variants') or [] if row.get('imageId'))
    if not ids: return
    keys = list(ids) + [ObjectId(value) for value in ids if ObjectId.is_valid(value)]
    media = await repo._db()['media'].find({'_id': {'$in': keys}, 'visibility': {'$ne': 'private'}, 'category': {'$nin': ['customer', 'guest', 'payment']}, 'guestId': {'$exists': False}, 'guestProfileId': {'$exists': False}, 'deletedAt': {'$exists': False}}, {'url': 1, 'alt': 1}).to_list(length=len(ids))
    by_id = {str(row['_id']): row for row in media}
    for product in products:
        for variant in product.get('variants') or []:
            media_row = by_id.get(str(variant.get('imageId')))
            variant['imageUrl'] = media_row.get('url') if media_row else None
        gallery = list(product.get('gallery') or [])
        primary = product.get('primaryImageId')
        if primary and not any(str(item.get('id') or item.get('mediaId')) == str(primary) for item in gallery): gallery.insert(0, {'id': primary})
        product['gallery'] = [{**item, **{key: row[key] for key in ('url', 'alt') if key in row}} if (row := by_id.get(str(item.get('id') or item.get('mediaId')))) else item for item in gallery]


async def list_products(
    db: Session, *, tenant_slug: str, db_name: str, **filters: Any
) -> dict[str, Any]:
    repo = MongoRepository(db_name, CommerceProduct)
    variant_repo = MongoRepository(db_name, CommerceVariant)
    variant_col = repo._db()["commerce_variants"]
    conditions = []
    if search := str(filters.get("search") or "").strip():
        conditions.append({"$or": [{key: {"$regex": re.escape(search), "$options": "i"}} for key in ("name", "sku", "slug")]})
    if category := filters.get("category"):
        if str(category).strip().lower() not in ("all", "undefined", "null", "", "none"):
            conditions.append({"$or": [{"categoryIds": category}, {"categorySlugs": category}, {"primaryCategoryId": category}]})
    for parameter, field in (("status", "status"), ("product_type", "type")):
        if filters.get(parameter):
            conditions.append({field: filters[parameter]})
    if variant_filters := filters.get("variant_filters"):
        conditions.extend(variant_filters)
    query = {"$and": conditions} if conditions else {}
    page = max(1, int(filters.get("page") or 1))
    per_page = max(1, min(100, int(filters.get("per_page") or 12)))
    count_task = repo._col().count_documents(query)
    find_task = repo._col().find(query).sort([("createdAt", -1), ("_id", -1)]).skip((page - 1) * per_page).limit(per_page).to_list(length=per_page)
    total, docs = await asyncio.gather(count_task, find_task)
    results = [repo.model_cls(**repo._insert_id(doc)).model_dump(by_alias=True) for doc in docs]
    if not results:
        return {"data": [], "total": total, "filters": {}}

    # Fetch variants once for the requested page, both for the embedded list
    # and its count, rather than scanning the entire catalogue twice.
    all_pids: list[str] = [str(p.get("id") or p.get("_id")) for p in results if p.get("id") or p.get("_id")]
    all_oids = [repo._to_object_id(pid) for pid in all_pids]
    match_keys = list(set(all_pids + [oid for oid in all_oids if isinstance(oid, ObjectId)]))

    variants_cursor = variant_col.find({"productId": {"$in": match_keys}})
    variant_docs = await variants_cursor.to_list(None)

    variants_by_pid: dict[str, list[dict[str, Any]]] = {}
    for d in variant_docs:
        pid_str = str(d.get("productId", ""))
        variants_by_pid.setdefault(pid_str, []).append(
            variant_repo.model_cls(**variant_repo._insert_id(d)).model_dump(by_alias=True)
        )

    for p in results:
        pid = str(p.get("id") or p.get("_id") or "")
        p_variants = variants_by_pid.get(pid, [])
        p["variants"] = p_variants
        p["variantCount"] = len(p_variants)
        p["variant_count"] = p["variantCount"]

    await _attach_product_media(repo, results)
    return {"data": results, "total": total, "filters": {}}


async def list_variants_for_products(
    db: Session, *, tenant_slug: str, db_name: str, product_ids: list[str]
) -> list[dict[str, Any]]:
    if not product_ids:
        return []
    repo = MongoRepository(db_name, CommerceVariant)
    oids = [repo._to_object_id(pid) for pid in product_ids]
    all_keys = list(set(product_ids + [oid for oid in oids if isinstance(oid, ObjectId)]))
    items = await repo.list({"productId": {"$in": all_keys}})
    return [item.model_dump(by_alias=True) for item in items]


async def get_product_detail(db_name: str, product_id: str) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceProduct)
    item = await repo.get(product_id)
    if not item:
        return None
    product = item.model_dump(by_alias=True)
    variant_repo = MongoRepository(db_name, CommerceVariant)
    oid = repo._to_object_id(str(item.id))
    variant_query = {"productId": {"$in": [oid, str(item.id)]}} if isinstance(oid, ObjectId) else {"productId": str(item.id)}
    cursor = variant_repo._col().find(variant_query)
    docs = await cursor.to_list(length=None)
    from app.repositories.commerce.product_mutations import source_hash
    raw_product = await repo._col().find_one({'_id':repo._to_object_id(product_id)})
    product['sourceHash'] = source_hash(raw_product,docs)
    product["variants"] = [variant_repo.model_cls(**variant_repo._insert_id(d)).model_dump(by_alias=True) for d in docs]
    product["variantCount"] = len(product["variants"])
    product["variant_count"] = len(product["variants"])
    await _attach_product_media(repo, [product])
    return product


async def get_product_by_slug(db: Session, *, db_name: str, slug: str) -> dict[str, Any] | None:
    repo = MongoRepository(db_name, CommerceProduct)
    item = await repo.find_one({"slug": slug})
    if not item:
        return None
    product = item.model_dump(by_alias=True)
    variant_repo = MongoRepository(db_name, CommerceVariant)
    oid = repo._to_object_id(str(item.id))
    variant_query = {"productId": {"$in": [oid, str(item.id)]}} if isinstance(oid, ObjectId) else {"productId": str(item.id)}
    cursor = variant_repo._col().find(variant_query)
    docs = await cursor.to_list(length=None)
    product["variants"] = [variant_repo.model_cls(**variant_repo._insert_id(d)).model_dump(by_alias=True) for d in docs]
    product["variantCount"] = len(product["variants"])
    product["variant_count"] = len(product["variants"])
    return product


async def create_product(db: Session, *, tenant_slug: str, db_name: str, **data: Any) -> dict[str, Any]:
    from hashlib import sha256
    import json
    from fastapi import HTTPException
    from app.repositories.commerce.product_attributes import validate_product_attributes
    from app.services.kalp_hotel.transaction_support import transaction_support
    product_repo = MongoRepository(db_name, CommerceProduct)
    database = product_repo._db()
    payload = dict(data["payload"])
    key = data.get('request_key')
    signature = sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    receipt_id = sha256(f"product-create:{data.get('actor_user_id')}:{key}".encode()).hexdigest() if key else None
    if receipt_id:
        receipt = await database['commerce_command_receipts'].find_one({'_id': receipt_id})
        if receipt:
            if receipt['signature'] != signature: raise HTTPException(409, 'This retry key was already used for different product details. Review the saved product before creating another.')
            saved = await get_product_detail(db_name, receipt['productId'])
            if not saved: raise HTTPException(409, 'The previously created product is no longer available. Review the catalog before creating another.')
            return saved
    await validate_product_attributes(database, db_name, payload)
    variants = list(payload.pop('variants', []))
    if len(variants) > 1000: raise HTTPException(422, 'A product supports up to 1,000 variants.')
    support = await transaction_support(database) if variants else {'supported': False, 'status': 'unsupported'}
    if variants and support['status'] == 'unknown':
        raise HTTPException(503, 'Database write capability could not be checked. No product or variant was created.')
    pid = ObjectId()
    payload['price'] = float(payload.get('price') if payload.get('price') is not None else (payload.get('pricing') or {}).get('price', 0))
    product = product_repo._ensure_timestamps(payload)
    CommerceProduct.model_validate({**product, 'id': str(pid)})
    product['_id'] = pid
    planned = []; seen = set()
    for raw in variants:
        sku = raw.get('sku') or f"{payload.get('sku') or pid}-VAR"
        if sku.casefold() in seen: raise HTTPException(422, 'Variant SKUs must be unique.')
        seen.add(sku.casefold())
        values = {'productId': pid, 'sku': sku, 'title': raw.get('title') or sku,
            'price': float(raw.get('price', 0)), 'stock': int(raw.get('stock', 0)), 'currency': raw.get('currency') or 'INR',
            'compareAtPrice': raw.get('compareAtPrice'), 'imageId': raw.get('imageId'), 'optionValues': raw.get('optionValues') or {},
            'attributeValues': raw.get('attributeValues') or [], 'status': raw.get('status') or 'active'}
        vid = ObjectId()
        CommerceVariant.model_validate({**values, 'id': str(vid)})
        planned.append({'_id': vid, **product_repo._ensure_timestamps(values)})
    async def persist(transaction):
        if seen and await database['commerce_variants'].find_one({'sku': {'$in': [item['sku'] for item in planned]}}, session=transaction):
            raise HTTPException(409, 'A variant SKU is already used in this business.')
        await database['commerce_products'].insert_one(product, session=transaction)
        if planned: await database['commerce_variants'].insert_many(planned, session=transaction)
        if receipt_id:
            await database['commerce_command_receipts'].insert_one({'_id': receipt_id, 'signature': signature, 'productId': str(pid)}, session=transaction)
    if support['supported']:
        from pymongo.errors import DuplicateKeyError
        try:
            async with await database.client.start_session() as transaction: await transaction.with_transaction(persist)
        except DuplicateKeyError:
            receipt = await database['commerce_command_receipts'].find_one({'_id':receipt_id}) if receipt_id else None
            if not receipt or receipt['signature'] != signature: raise HTTPException(409, 'The product or retry key conflicts with an existing record.')
            return await get_product_detail(db_name, receipt['productId'])
    else:
        # Standalone MongoDB fallback: insert product then variants sequentially, cleaning up on failure.
        try:
            await persist(None)
        except Exception:
            await database['commerce_products'].delete_one({'_id': pid})
            raise
    return await get_product_detail(db_name, str(pid))


async def update_product(
    db: Session, *, tenant_slug: str, db_name: str, actor_user_id: str,
    product_id: str, payload: dict[str, Any]
) -> dict[str, Any] | None:
    from app.repositories.commerce.product_mutations import update_catalog_product
    await update_catalog_product(db_name,product_id,payload,actor_user_id)
    return await get_product_detail(db_name,product_id)


async def delete_product(
    db: Session, *, tenant_slug: str, db_name: str, actor_user_id: str, product_id: str
) -> bool:
    repo = MongoRepository(db_name, CommerceProduct)
    # Also delete associated variants
    variant_repo = MongoRepository(db_name, CommerceVariant)
    oid = repo._to_object_id(str(product_id))
    del_query = {"productId": {"$in": [oid, str(product_id)]}} if isinstance(oid, ObjectId) else {"productId": str(product_id)}
    await variant_repo.delete_many(del_query)
    return await repo.delete(product_id)


async def delete_all_products(db: Session, *, db_name: str, tenant_slug: str) -> int:
    repo = MongoRepository(db_name, CommerceProduct)
    variant_repo = MongoRepository(db_name, CommerceVariant)
    await variant_repo.delete_many({})
    return await repo.delete_many({})
