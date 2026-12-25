from datetime import UTC, datetime, date
from decimal import Decimal, ROUND_HALF_UP
from fastapi import HTTPException
from app.repositories.kalp_hotel import coupons as repo, room_types, booking_sources
from app.schemas.kalp_hotel.coupons import CouponPolicy
from app.services.kalp_hotel.inventory_lock import inventory_lock


def public(row):
    return {'id': row['_id'], 'revision': row['revision'], 'usedCount': row['usedCount'], **row['policy']}


async def list_page(name, offset=0, limit=50, *, available_only=False):
    rows, total = await repo.list_page(name, offset, limit)
    now = datetime.now(UTC)
    if available_only:
        rows = [row for row in rows if row['policy']['active'] and
                datetime.fromisoformat(row['policy']['starts_at']) <= now < datetime.fromisoformat(row['policy']['expires_at']) and
                (row['policy']['max_total_uses'] is None or row['usedCount'] < row['policy']['max_total_uses'])]
    return {'contractVersion': 'hotel.coupons.v1', 'items': [public(row) for row in rows], 'offset': offset, 'limit': limit,
            'totalCatalogCount': total, 'nextOffset': offset + limit if offset + limit < total else None,
            'eligibilityCheckedOnQuote': True}


async def save(name, payload, actor, revision=None):
    policy = CouponPolicy.model_validate(payload.model_dump(exclude={'revision'})).model_dump(mode='json')
    from app.services import business_discounts
    if await business_discounts.find(name,policy['code']):raise HTTPException(409,'This code is managed in Business coupons.')
    async with inventory_lock(name):
        for identity in policy['room_type_ids']:
            kind = await room_types.get_by_id(name, identity)
            if not kind or kind.is_test or kind.sample_data: raise HTTPException(422, 'Coupon room type is unavailable in this business.')
        for identity in policy['booking_source_ids']:
            if not await booking_sources.collection(name).find_one({'_id': identity, 'active': True}): raise HTTPException(422, 'Coupon booking source is unavailable.')
        return public(await repo.save(name, policy, actor, revision))


async def apply_discount(name, data, quote):
    code = str(data.get('coupon_code') or '').strip().upper()
    if not code: return None
    if Decimal(str(data.get('manual_adjustment') or 0)):
        raise HTTPException(422, 'Choose either a coupon or a manual adjustment; they cannot be combined.')
    from app.services import business_discounts
    business_discounts.require(name,legacy=True)
    shared=await business_discounts.coupon(name,code,'booking',int(Decimal(str(quote['roomTotal']))*100),quote['currency'])
    if shared:return shared
    row = await repo.get(name, code)
    if not row: raise HTTPException(422, 'Coupon not found in this business.')
    policy = CouponPolicy.model_validate(row['policy'])
    previous = await repo.redeemed(name, row['_id'], data.get('_coupon_booking_id'))
    now = datetime.now(UTC)
    if not policy.active: raise HTTPException(422, 'Coupon is inactive.')
    if not policy.starts_at <= now < policy.expires_at: raise HTTPException(422, 'Coupon is outside its valid dates.')
    if policy.max_total_uses is not None and row['usedCount'] >= policy.max_total_uses and not previous:
        raise HTTPException(409, 'Coupon usage limit reached.')
    if policy.currency != quote['currency']: raise HTTPException(422, 'Coupon currency does not match this room.')
    if policy.room_type_ids and data['room_type_id'] not in policy.room_type_ids: raise HTTPException(422, 'Coupon does not apply to this room type.')
    if policy.booking_source_ids and data.get('booking_source_id') not in policy.booking_source_ids: raise HTTPException(422, 'Coupon does not apply to this booking source.')
    if quote['nights'] < policy.min_nights: raise HTTPException(422, 'Stay is shorter than the coupon minimum.')
    arrival, departure = date.fromisoformat(data['check_in']), date.fromisoformat(data['check_out'])
    if policy.stay_from and arrival < policy.stay_from or policy.stay_until and departure > policy.stay_until:
        raise HTTPException(422, 'Stay dates are outside the coupon date range.')
    if quote['adjustmentsApplied'] and not policy.allow_pricing_rules: raise HTTPException(422, 'Coupon cannot be combined with the applicable nightly pricing rule.')
    base = Decimal(str(quote['roomTotal']))
    if base < policy.minimum_room_total: raise HTTPException(422, 'Room charge is below the coupon minimum.')
    amount = policy.value if policy.discount_type == 'fixed' else base * policy.value / 100
    amount = min(base, amount, policy.maximum_discount if policy.maximum_discount is not None else base).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    return {'id': row['_id'], 'code': code, 'revision': row['revision'], 'amount': float(amount),
            'source': 'hotel_coupon', 'reason': policy.description, 'basis': 'room-before-invoice-tax', 'roomTotalBeforeDiscount': float(base)}
