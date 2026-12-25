from datetime import UTC, datetime
from pymongo.errors import DuplicateKeyError
from fastapi import HTTPException
from app.repositories.kalp_hotel.catalog_state import database, identity, digest


def coupon_id(name, code):
    return identity(name, 'coupon:' + code.strip().upper())


async def get(name, code, **kwargs):
    return await database(name)['hotel_coupons'].find_one({'_id': coupon_id(name, code)}, **kwargs)


async def list_page(name, offset, limit):
    table = database(name)['hotel_coupons']
    return await table.find().sort('_id', 1).skip(offset).limit(limit).to_list(length=limit), await table.count_documents({})


async def save(name, policy, actor, revision=None):
    table = database(name)['hotel_coupons']
    code = policy['code']; key = coupon_id(name, code)
    old = await get(name, code)
    if old and len(old.get('changes', [])) >= 10000:
        raise HTTPException(409, 'Coupon audit retention requires administrator reconciliation before another edit.')
    if revision is None and old:
        if old['policy'] == policy: return old
        raise HTTPException(409, 'Coupon code already exists. Edit the saved coupon with its revision.')
    if revision is not None and (not old or old['revision'] != revision):
        raise HTTPException(409, 'Coupon changed. Reload before editing.')
    if old and policy['max_total_uses'] is not None and old['usedCount'] > policy['max_total_uses']:
        raise HTTPException(422, 'Usage limit cannot be lower than already committed uses.')
    stamp = {'at': datetime.now(UTC), 'actorId': actor, 'revision': (old or {}).get('revision', 0) + 1,
             'action': 'hotel.coupon.configured', 'policyHash': digest(policy)}
    try:
        if not old:
            row = {'_id': key, 'policy': policy, 'revision': 1, 'usedCount': 0, 'changes': [stamp]}
            await table.insert_one(row)
            return row
        result = await table.update_one({'_id': key, 'revision': revision, 'usedCount': old['usedCount']},
            {'$set': {'policy': policy}, '$inc': {'revision': 1}, '$push': {'changes': stamp}})
        if result.matched_count != 1: raise HTTPException(409, 'Coupon changed. Reload before editing.')
    except DuplicateKeyError:
        raise HTTPException(409, 'Coupon code already exists.') from None
    return await get(name, code)


async def redeemed(name, coupon_identity, booking_id, **kwargs):
    if not booking_id: return None
    key = identity(name, 'coupon-use:' + coupon_identity + ':' + str(booking_id))
    return await database(name)['hotel_coupon_uses'].find_one({'_id': key}, **kwargs)


async def consume(name, coupon, booking_id, actor, transaction):
    """Caller commits the booking and coupon use in this same transaction."""
    db = database(name)
    if await redeemed(name, coupon['id'], booking_id, session=transaction): return
    if coupon.get('source')=='business_discount':
        from app.services import business_discounts
        business_discounts.require(name)
        current=await db['business_coupons'].find_one({'_id':coupon['id'],'revision':coupon['revision'],'active':True},session=transaction)
        if not current:raise HTTPException(409,'Coupon changed. Review the quote again.')
        latest=await business_discounts.coupon(name,coupon['code'],'booking',coupon['baseMinor'],coupon['currency'])
        if latest!=coupon:raise HTTPException(409,'Coupon changed. Review the quote again.')
        await db['hotel_coupon_uses'].insert_one({'_id':identity(name,'coupon-use:'+coupon['id']+':'+str(booking_id)),
            'couponId':coupon['id'],'bookingId':str(booking_id),'coupon':coupon,'actorId':actor,'at':datetime.now(UTC)},session=transaction)
        return
    row = await get(name, coupon['code'], session=transaction)
    if not row or row['revision'] != coupon['revision']: raise HTTPException(409, 'Coupon changed. Review the quote again.')
    query = {'_id': row['_id'], 'revision': row['revision']}
    maximum = row['policy'].get('max_total_uses')
    if maximum is not None: query['usedCount'] = {'$lt': maximum}
    changed = await db['hotel_coupons'].update_one(query, {'$inc': {'usedCount': 1}}, session=transaction)
    if changed.matched_count != 1: raise HTTPException(409, 'Coupon usage limit reached. Review charges without this coupon.')
    await db['hotel_coupon_uses'].insert_one({'_id': identity(name, 'coupon-use:' + coupon['id'] + ':' + str(booking_id)),
        'couponId': coupon['id'], 'bookingId': str(booking_id), 'coupon': coupon, 'actorId': actor,
        'at': datetime.now(UTC)}, session=transaction)
