"""Saved price planning uses configured rates, without allocating inventory."""
from datetime import UTC, datetime
from decimal import Decimal
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.repositories.kalp_hotel import catalog_state as store, room_types
from app.services.kalp_hotel.base_quote import quote as room_quote
from app.services.kalp_hotel.inventory_lock import inventory_lock


async def quote(name, payload):
    lines = []; currencies = set()
    for line in payload.lines:
        kind = await room_types.get_by_id(name, line.room_type_id)
        if not kind or kind.is_test or kind.sample_data: raise HTTPException(422, 'Select an operational room type in this business.')
        from app.services.kalp_hotel.room_type_options import require_type
        await require_type(name, line.room_type_id)
        allocations = []
        adjustment_cents = int(line.manual_adjustment * 100)
        for index in range(line.room_count):
            adults = line.adults // line.room_count + (index < line.adults % line.room_count)
            children = line.children // line.room_count + (index < line.children % line.room_count)
            quantity = None if line.meal_quantity is None else line.meal_quantity // line.room_count + (index < line.meal_quantity % line.room_count)
            adjustment = (abs(adjustment_cents) // line.room_count + (index < abs(adjustment_cents) % line.room_count)) * (-1 if adjustment_cents < 0 else 1)
            request = {'check_in': payload.check_in.isoformat(), 'check_out': payload.check_out.isoformat(),
                'room_type_id': line.room_type_id, 'nightly_rate_override': line.nightly_rate_override, 'adults': adults, 'children': children, 'meal_quantity': quantity,
                'meal_plan_id': line.meal_plan_id, 'coupon_code': line.coupon_code, 'booking_source_id': payload.booking_source_id,
                'manual_adjustment': Decimal(adjustment) / 100, 'manual_adjustment_reason': line.manual_adjustment_reason}
            priced = await room_quote(name, request); currencies.add(priced['currency'])
            allocations.append({'index': index, 'adults': adults, 'children': children, 'quote': priced,
                'occupancyWithinTypeLimit': adults + children <= kind.max_occupancy,
                'hasAdult': adults >= 1})
        lines.append({'key': line.key, 'roomTypeId': line.room_type_id, 'roomCount': line.room_count,
            'mealQuantityScope': 'line-total-per-night', 'mealQuantity': sum(a['quote']['mealQuantity'] for a in allocations),
            'total': float(sum((Decimal(str(a['quote']['total'])) for a in allocations), Decimal(0))), 'allocations': allocations})
    if len(currencies) != 1: raise HTTPException(422, 'An estimate must use one currency.')
    result = {'contractVersion': 'hotel.estimates.v1', 'pricingOnly': True, 'availabilityChecked': False,
        'inventoryReserved': False, 'currency': next(iter(currencies)), 'taxBasis': 'net-before-invoice-tax',
        'lines': lines, 'total': float(sum((Decimal(str(line['total'])) for line in lines), Decimal(0)))}
    result['quoteHash'] = store.digest([store.identity(name, 'estimate'), payload.model_dump(mode='json', exclude={'request_key', 'quote_hash'}), result])
    return result


def identity(name, actor, key):
    return store.identity(name, 'estimate:' + actor + ':' + key)


async def read(name, actor, key):
    row = await store.database(name)['hotel_estimates'].find_one({'_id': identity(name, actor, key)})
    if not row: raise HTTPException(404, 'Estimate not found in this business for this actor.')
    return {k: v for k, v in row.items() if k not in {'_id', '_property_id', 'requestHash'}}


async def save(name, payload, actor):
    table = store.database(name)['hotel_estimates']
    key = identity(name, actor, payload.request_key)
    signature = store.digest(payload.model_dump(mode='json'))
    async with inventory_lock(name):
        old = await table.find_one({'_id': key})
        if old:
            if old['requestHash'] != signature: raise HTTPException(409, 'Estimate request key already has another snapshot.')
            return await read(name, actor, payload.request_key)
        result = await quote(name, payload)
        if payload.quote_hash != result['quoteHash']: raise HTTPException(409, 'Estimate rates changed. Review a fresh quote.')
        try:
            await table.insert_one({'_id': key, 'id': key, 'requestHash': signature,
                'input': payload.model_dump(mode='json', exclude={'quote_hash'}), 'quote': result,
                'actorId': actor, 'createdAt': datetime.now(UTC), 'action': 'hotel.estimate.saved'})
        except DuplicateKeyError:
            raise HTTPException(409, 'Estimate was saved concurrently. Read its request key before retrying.') from None
    return await read(name, actor, payload.request_key)
