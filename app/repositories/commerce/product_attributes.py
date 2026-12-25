"""Validate product attributes against definitions in the selected tenant store."""
import math
import json
from collections import Counter
from bson import ObjectId
from fastapi import HTTPException
from app.repositories.commerce.attribute_sets import attribute_authoring_context


def eligible_group(group):
    bindings = {str(value).lower() for value in group.get('vertical_bindings', [])}
    # Older business catalogs also use descriptive industry tags here.
    bindings &= {'commerce', 'ecommerce', 'hotel', 'hospitality', 'travel', 'cms'}
    return (str(group.get('status') or 'active').lower() == 'active'
        and str(group.get('appliesTo') or 'product').lower() in {'product', 'all', 'both'}
        and (not bindings or bool(bindings & {'commerce', 'ecommerce'})))


def valid_value(attribute, value):
    kind = attribute.get('type') or 'text'
    options = attribute.get('options') or []
    if kind == 'boolean': return isinstance(value, bool)
    if kind == 'number': return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if kind == 'select': return isinstance(value, str) and value in options
    if kind == 'multiselect': return isinstance(value, list) and all(isinstance(item, str) and item in options for item in value) and len(value) == len(set(value))
    return isinstance(value, str) and len(value) <= 10000


async def validate_product_attributes(database, db_name, product, previous=None):
    previous = previous or {}
    from app.repositories.commerce.product_media import validate_product_media
    await validate_product_media(database, product, previous)
    validate_prices(product.get('pricing') or {}, previous.get('pricing') or {})
    context = await attribute_authoring_context(db_name=db_name)
    product_type = product.get('productTypeKey')
    if product_type and product_type != previous.get('productTypeKey') and product_type not in {row['key'] for row in context['productTypes']}:
        raise HTTPException(422, 'The product format is not configured in this business.')
    groups = {group['id']: group for group in context['attributeSets']}
    for group in context['attributeSets']:
        aliases = [item for item in context['attributeSets'] if item.get('key') == group.get('key')]
        if group.get('key') and len(aliases) == 1: groups.setdefault(group['key'], group)
    selected = product.get('attributeSetIds') or []
    prior_groups = previous.get('attributeSetIds') or []
    if len(selected) != len(set(selected)): raise HTTPException(422, 'Choose each attribute group only once.')
    resolved_ids = [groups[value]['id'] for value in selected if value in groups]
    if len(resolved_ids) != len(set(resolved_ids)): raise HTTPException(422, 'Choose each attribute group only once, using its saved identity.')
    categories = product.get('categoryIds') or []
    category_keys = categories + [ObjectId(value) for value in categories if ObjectId.is_valid(value)]
    category_rows = await database['commerce_categories'].find({'_id': {'$in': category_keys}}).to_list(length=len(categories)) if categories else []
    if any(str(value) not in {str(row['_id']) for row in category_rows} and value not in previous.get('categoryIds', []) for value in categories):
        raise HTTPException(422, 'A category does not belong to this business.')
    category_groups = {str(value) for row in category_rows for value in row.get('attributeSetIds', [])}
    attributes = {}; ambiguous = set()
    for identifier in selected:
        group = groups.get(identifier)
        if not group:
            if identifier in prior_groups: continue  # retain unresolved historical references, never offer new ones
            raise HTTPException(422, 'An attribute group does not belong to this business.')
        if identifier not in prior_groups and (not eligible_group(group) or category_groups and not {identifier, group['id'], group.get('key')} & category_groups):
            raise HTTPException(422, 'This attribute group is not available for the selected product/category.')
        for attribute in group['attributes']:
            for key in {str(attribute.get('id') or ''), str(attribute.get('key') or '')} - {''}:
                if key in attributes and attributes[key] != attribute: ambiguous.add(key)
                attributes[key] = attribute
    validate_values(attributes, ambiguous, product.get('productAttributes') or [], previous.get('productAttributes') or [], required=True)
    previous_variants = {str(item.get('id') or item.get('_id') or ''): item for item in previous.get('variants', [])}
    for variant in product.get('variants') or []:
        old = previous_variants.get(str(variant.get('id') or variant.get('_id') or ''), {})
        validate_prices(variant, old)
        validate_values(attributes, ambiguous, variant.get('attributeValues') or [], old.get('attributeValues') or [], required=False)
    def combinations(variants):
        return Counter(json.dumps(row['optionValues'], sort_keys=True) for row in variants if row.get('optionValues') and row.get('status') != 'archived')
    prior_combinations = combinations(previous.get('variants') or [])
    if any(count > max(1, prior_combinations[key]) for key, count in combinations(product.get('variants') or []).items()):
        raise HTTPException(422, 'Each available variant must have a distinct combination of options.')
    prior_options = previous.get('options') or []
    for option in product.get('options') or []:
        if option.get('attributeSetId') and option['attributeSetId'] not in selected and option not in prior_options:
            raise HTTPException(422, 'A variant option refers to an unassigned attribute group.')


def validate_prices(value, previous):
    price, retail = value.get('price', 0), value.get('compareAtPrice')
    if previous and json.dumps((price, retail)) == json.dumps((previous.get('price', 0), previous.get('compareAtPrice'))): return
    if not isinstance(price, (int, float)) or isinstance(price, bool) or not math.isfinite(price) or price < 0:
        raise HTTPException(422, 'The effective price must be zero or more.')
    if retail is not None and (not isinstance(retail, (int, float)) or isinstance(retail, bool) or not math.isfinite(retail) or retail <= price):
        raise HTTPException(422, 'Sale price must be zero or more and strictly less than retail price. Clear the comparison price when there is no sale.')


def validate_values(attributes, ambiguous, values, previous, *, required):
    old_values = {item['attributeId']: item.get('value') for item in previous}
    seen = set()
    for item in values:
        identifier, value = item['attributeId'], item.get('value')
        if identifier in seen: raise HTTPException(422, 'An attribute value was supplied more than once.')
        seen.add(identifier)
        attribute = attributes.get(identifier)
        unchanged = identifier in old_values and json.dumps(value,sort_keys=True) == json.dumps(old_values[identifier],sort_keys=True)
        if identifier in ambiguous:
            if unchanged: continue
            raise HTTPException(422, 'This attribute code has conflicting definitions in the assigned groups. Resolve the catalog definitions before changing it.')
        if not attribute or attribute.get('enabled') is False:
            if unchanged: continue
            raise HTTPException(422, 'An attribute is outside this product’s assigned groups or is disabled.')
        empty = value is None or value == '' or value == []
        if empty and not attribute.get('required'): continue
        if not valid_value(attribute, value) and not unchanged:
            raise HTTPException(422, f"Choose a valid value for {attribute.get('label') or identifier}.")
    for attribute in {id(value): value for value in attributes.values()}.values():
        if required and attribute.get('required') and attribute.get('enabled') is not False:
            matching = [item.get('value') for item in values if item['attributeId'] in {attribute.get('id'), attribute.get('key')}]
            if not matching or matching[0] is None or matching[0] == '' or matching[0] == []:
                raise HTTPException(422, f"{attribute.get('label') or attribute['key']} is required.")
