"""Atomic catalog edits keep variant identities, stock history and order references."""
from datetime import UTC, datetime
from hashlib import sha256
import json
from bson import ObjectId
from fastapi import HTTPException
from app.repositories.base import MongoRepository
from app.models.commerce.products import CommerceProduct, CommerceVariant


def source_hash(product, variants):
    return sha256(json.dumps({'product':product,'variants':sorted(variants,key=lambda row:str(row['_id']))},sort_keys=True,default=str,separators=(',',':')).encode()).hexdigest()


async def update_catalog_product(db_name, product_id, payload, actor):
    repo=MongoRepository(db_name,CommerceProduct)
    database=repo._db()
    oid=repo._to_object_id(product_id)
    values=dict(payload)
    expected=values.pop('sourceHash',None)
    variants=values.pop('variants',None)
    query={'productId':{'$in':[oid,str(product_id)]}}
    from app.services.kalp_hotel.transaction_support import transaction_support
    capability = await transaction_support(database)
    if capability['status'] == 'unknown':
        raise HTTPException(503, 'Database write capability could not be checked. Your product edits have not been saved; try again.')

    async def save(transaction):
        current=await database['commerce_products'].find_one({'_id':oid},session=transaction)
        if not current: raise HTTPException(404,'Product not found in this business.')
        previous=await database['commerce_variants'].find(query,session=transaction).to_list(length=None)
        if expected and source_hash(current,previous)!=expected:
            raise HTTPException(409,'Product or stock changed. Reload the product before saving.')
        changes=dict(values)
        if changes.get('pricing') is not None:
            changes['pricing']={**current.get('pricing',{}),**changes['pricing']}
            changes['price']=changes['pricing'].get('price',current.get('price',0))
        changes['updatedAt']=datetime.now(UTC)
        from app.repositories.commerce.product_attributes import validate_product_attributes
        await validate_product_attributes(database, db_name, {**current, **changes, "variants": variants if variants is not None else previous}, {**current, "variants": previous})
        prior_by_id={str(row['_id']):row for row in previous}
        plans=[];seen_ids=set();seen_skus=set()
        if variants is not None:
            if len(variants)>1000: raise HTTPException(422,'A product can edit up to 1,000 variants at once.')
            for raw in variants:
                raw=dict(raw)
                identifier=str(raw.pop('id',None) or '')
                sku=str(raw.get('sku') or '').strip()
                if not sku: raise HTTPException(422,'Every variant needs its own SKU.')
                # Legacy editors without ids can still identify an existing SKU.
                matches=[row for row in previous if row.get('sku')==sku]
                if not identifier and len(matches)==1: identifier=str(matches[0]['_id'])
                old=prior_by_id.get(identifier)
                if identifier in seen_ids or sku.casefold() in seen_skus: raise HTTPException(422,'Variant identifiers and SKUs must be unique within this product.')
                if old and sku!=old.get('sku'): raise HTTPException(409,'Existing variant SKUs are stable. Archive a variant and add a new SKU instead.')
                identifier=identifier or str(ObjectId())
                key=repo._to_object_id(identifier)
                if not old and await database['commerce_variants'].find_one({'_id':key},session=transaction): raise HTTPException(409,'A variant identifier belongs to another product.')
                if not old and await database['commerce_variants'].find_one({'sku':sku},session=transaction): raise HTTPException(409,'This variant SKU is already in use.')
                seen_ids.add(identifier);seen_skus.add(sku.casefold())
                variant_values={**raw,'sku':sku,'productId':oid,'updatedAt':datetime.now(UTC)}
                if not old: variant_values={'title':sku,'price':0,'stock':0,'currency':'INR','status':'active',**variant_values}
                CommerceVariant.model_validate({**(old or {}),**variant_values,'id':identifier})
                comparable = ('title','sku','price','stock','currency','compareAtPrice','imageId','status','optionValues','attributeValues')
                old_normalized = CommerceVariant.model_validate({**old,'id':identifier}).model_dump() if old else {}
                new_normalized = CommerceVariant.model_validate({**(old or {}),**variant_values,'id':identifier}).model_dump()
                if not old or any(old_normalized.get(field) != new_normalized.get(field) for field in comparable):
                    plans.append((key,variant_values,old))
        removed=[row['_id'] for row in previous if str(row['_id']) not in seen_ids] if variants is not None else []
        if transaction is None:
            # Standalone MongoDB fallback: validate product CAS first, then apply variant writes sequentially.
            checks = [{key: current[key] if key in current else {'$exists': False}} for key in changes]
            changes['lastMobileEdit'] = {'actorId': str(actor), 'at': datetime.now(UTC), 'fields': sorted(values)}
            result = await database['commerce_products'].update_one({'_id':oid,'$and':checks},{'$set':changes})
            if result.matched_count != 1: raise HTTPException(409, 'Product changed while saving. Reload before retrying.')
            for key,values_for_variant,old in plans:
                if old:
                    await database['commerce_variants'].update_one({'_id':key,'productId':{'$in':[oid,str(product_id)]}},{'$set':values_for_variant})
                else:
                    await database['commerce_variants'].insert_one({'_id':key,'createdAt':datetime.now(UTC),**values_for_variant})
            if variants is not None and removed:
                await database['commerce_variants'].update_many({'_id':{'$in':removed}},{'$set':{'status':'archived','updatedAt':datetime.now(UTC)}})
            await database['audit_events'].insert_one({'action':'commerce.product.updated','productId':str(product_id),'actorId':str(actor),'at':datetime.now(UTC),'variantIds':list(seen_ids)})
            return
        # All validation precedes the first mutation; the transaction also
        # protects concurrent checkout stock reservations from stale edits.
        await database['commerce_products'].update_one({'_id':oid},{'$set':changes},session=transaction)
        for key,values_for_variant,old in plans:
            if old:
                await database['commerce_variants'].update_one({'_id':key,'productId':{'$in':[oid,str(product_id)]}},{'$set':values_for_variant},session=transaction)
            else:
                await database['commerce_variants'].insert_one({'_id':key,'createdAt':datetime.now(UTC),**values_for_variant},session=transaction)
        if variants is not None:
            if removed: await database['commerce_variants'].update_many({'_id':{'$in':removed}},{'$set':{'status':'archived','updatedAt':datetime.now(UTC)}},session=transaction)
        await database['audit_events'].insert_one({'action':'commerce.product.updated','productId':str(product_id),'actorId':str(actor),'at':datetime.now(UTC),'variantIds':list(seen_ids)},session=transaction)
    if capability['supported']:
        async with await database.client.start_session() as transaction:
            await transaction.with_transaction(save)
    else:
        await save(None)
