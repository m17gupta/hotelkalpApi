"""New product image assignments must resolve in the current business library."""
from bson import ObjectId
from fastapi import HTTPException


async def validate_product_media(database, product, previous=None):
    previous = previous or {}
    def gallery_ids(value):
        return {str(row.get('id') or row.get('mediaId')) for row in value.get('gallery') or [] if isinstance(row, dict) and (row.get('id') or row.get('mediaId'))}
    wanted = gallery_ids(product) - gallery_ids(previous)
    if product.get('primaryImageId') and product['primaryImageId'] != previous.get('primaryImageId'):
        wanted.add(str(product['primaryImageId']))
    old_variants = {str(row.get('id') or row.get('_id')): row for row in previous.get('variants') or []}
    for row in product.get('variants') or []:
        old = old_variants.get(str(row.get('id') or row.get('_id')), {})
        if row.get('imageId') and row['imageId'] != old.get('imageId'):
            wanted.add(str(row['imageId']))
    if not wanted:
        return
    keys = list(wanted) + [ObjectId(value) for value in wanted if ObjectId.is_valid(value)]
    records = await database['media'].find({'_id': {'$in': keys}, 'visibility': {'$ne': 'private'}, 'category': {'$nin': ['customer', 'guest', 'payment']}, 'guestId': {'$exists': False}, 'guestProfileId': {'$exists': False}, 'deletedAt': {'$exists': False}}).to_list(length=len(wanted))
    images = {str(row['_id']): row for row in records if row.get('url') and (str(row.get('type', '')).lower().startswith('image/') or str(row.get('type', '')).lower().lstrip('.') in {'jpg', 'jpeg', 'png', 'webp', 'avif', 'gif', 'svg'})}
    if wanted - images.keys():
        raise HTTPException(422, 'Choose a public image from this business library.')
    for item in product.get('gallery') or []:
        if isinstance(item, dict) and (record := images.get(str(item.get('id') or item.get('mediaId')))):
            item['url'] = record['url']
