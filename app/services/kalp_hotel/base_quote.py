"""Room-night quotes with explicit extra-person rates; unrelated rate rules remain separate."""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import json
from fastapi import HTTPException
from app.db.hotel_scope import property_identity
from app.db.mongo import get_runtime_motor_database
from app.core.config import get_settings
from app.repositories.kalp_hotel import room_types, rooms, pricing, pricing_rules


async def compute_blueprint_tax(db_name: str, subtotal: Decimal) -> dict:
    """Compute tax from business_blueprints_v2 commerce.tax / Currencies & Taxes."""
    if subtotal <= 0:
        return {
            "subtotalBeforeTax": 0.0,
            "taxRate": 0.0,
            "taxAmount": 0.0,
            "pricesIncludeTax": False,
            "taxBreakdown": [],
            "totalWithTax": 0.0,
        }
    try:
        mongo_db = get_runtime_motor_database(get_settings(), database_name=db_name)
        bp = await mongo_db["business_blueprints_v2"].find_one({}, {"verticals.commerce.configuration.tax": 1, "verticals.commerce.configuration.pricing": 1}) or {}
    except Exception:
        bp = {}
    commerce_cfg = (((bp.get("verticals") or {}).get("commerce") or {}).get("configuration") or {})
    tax_cfg = commerce_cfg.get("tax") if isinstance(commerce_cfg.get("tax"), dict) else {}
    pricing_cfg = commerce_cfg.get("pricing") if isinstance(commerce_cfg.get("pricing"), dict) else {}
    prices_include_tax = bool(tax_cfg.get("pricesIncludeTax", pricing_cfg.get("pricesIncludeTax", False)))
    raw_rules = tax_cfg.get("taxRules") if isinstance(tax_cfg.get("taxRules"), list) else []
    rules = []
    total_rate = Decimal("0")
    for idx, rule in enumerate(raw_rules):
        if not isinstance(rule, dict):
            continue
        try:
            rate = Decimal(str(rule.get("rate") or 0))
        except (InvalidOperation, ValueError):
            continue
        if not rate.is_finite() or rate <= 0:
            continue
        total_rate += rate
        rules.append({
            "id": str(rule.get("id") or f"rule-{idx + 1}"),
            "label": str(rule.get("label") or "Tax"),
            "region": str(rule.get("region") or ""),
            "rate": float(rate),
        })

    if total_rate <= 0:
        sub_val = float(subtotal.quantize(Decimal(".01"), rounding=ROUND_HALF_UP))
        return {
            "subtotalBeforeTax": sub_val,
            "taxRate": 0.0,
            "taxAmount": 0.0,
            "pricesIncludeTax": prices_include_tax,
            "taxBreakdown": [],
            "totalWithTax": sub_val,
        }

    if prices_include_tax:
        tax_total = (subtotal * total_rate / (Decimal("100") + total_rate)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        sub_before_tax = (subtotal - tax_total).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        total_with_tax = subtotal.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    else:
        sub_before_tax = subtotal.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        tax_total = (subtotal * total_rate / Decimal("100")).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        total_with_tax = (sub_before_tax + tax_total).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)

    breakdown = []
    for r in rules:
        r_rate = Decimal(str(r["rate"]))
        r_amt = (tax_total * r_rate / total_rate).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        breakdown.append({**r, "amount": float(r_amt)})

    return {
        "subtotalBeforeTax": float(sub_before_tax),
        "taxRate": float(total_rate),
        "taxAmount": float(tax_total),
        "pricesIncludeTax": prices_include_tax,
        "taxBreakdown": breakdown,
        "totalWithTax": float(total_with_tax),
    }


async def quote(db_name, data):
    try:
        nights = (date.fromisoformat(data['check_out']) - date.fromisoformat(data['check_in'])).days
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, 'Enter valid arrival and departure dates.') from None
    if nights < 1 or nights > 366 or data.get('arrival_time'):
        raise HTTPException(422, 'Base-night quotes support 1–366 date-based nights. Timed stays need an explicit charge policy.')
    kind = await room_types.get_by_id(db_name, data['room_type_id'])
    if not kind or kind.is_test or kind.sample_data:
        raise HTTPException(422, 'Choose an operational room type.')
    source = data.get('quote_source', 'room_type')
    if source not in ('room_type', 'room_rate'):
        raise HTTPException(422, 'Choose room-type base price or an individual room rate.')
    rate = kind.base_price
    source_id = str(kind.id)
    booking_override = data.get('_booking_rate_override')
    if booking_override:
        rate = booking_override['nightlyRate']
    elif source == 'room_rate':
        matches = [row for row in await rooms.list_all(db_name) if str(row.room_number).strip() == str(data.get('room_number') or '').strip() and row.room_type_id == str(kind.id) and not row.is_test and not row.sample_data]
        if len(matches) != 1:
            raise HTTPException(422, 'Select a unique room assigned to this room type.')
        rates = [row for row in await pricing.list_all(db_name) if row.room_id == str(matches[0].id) and not row.is_test and not row.sample_data]
        if len(rates) != 1:
            raise HTTPException(422, 'Exactly one individual room rate is required. Configure Room rates first.')
        rate, source_id = rates[0].base_price, str(rates[0].id)
    try:
        amount = Decimal(str(rate))
        if not amount.is_finite() or amount <= 0: raise ValueError()
    except (ValueError, InvalidOperation):
        raise HTTPException(422, 'Save a positive base price before quoting.') from None
    try:
        adjustment = Decimal(str(data.get('manual_adjustment') or 0))
        if not adjustment.is_finite(): raise ValueError()
    except (ValueError, InvalidOperation):
        raise HTTPException(422, 'Enter a valid manual adjustment.') from None
    reason = str(data.get('manual_adjustment_reason') or '').strip()
    if adjustment<0:
        from app.services.business_discounts import require as require_discount
        require_discount(db_name,'manual',legacy=True)
    if adjustment and not reason: raise HTTPException(422, 'Explain the manual adjustment.')
    guests = int(data.get('adults', 1)) + int(data.get('children', 0))
    included = kind.default_occupancy if kind.default_occupancy is not None else kind.max_occupancy
    if included < 1 or included > kind.max_occupancy:
        raise HTTPException(422, 'Review the configured normal and maximum room occupancy.')
    extra_guests = max(0,guests-included)
    extra_rate = Decimal(str(kind.extra_person_price))
    if not extra_rate.is_finite() or extra_rate < 0 or extra_rate*100 != (extra_rate*100).to_integral_value():
        raise HTTPException(422,'Review the room type extra-person nightly charge.')
    rules = [row.model_dump(by_alias=True) for row in await pricing_rules.list_all(db_name) if row.room_type_id == str(kind.id) and row.enabled and not row.is_test and not row.sample_data]
    from app.services.kalp_hotel.rate_calendar import calendar
    nightly = calendar(amount, date.fromisoformat(data['check_in']), date.fromisoformat(data['check_out']), guests, [] if booking_override else rules, extra_rate)
    # Reviewed edits explicitly supply this key, including None when restoring
    # defaults. Never let a stored creation rate override that reviewed choice.
    override = data.get('nightly_rate_override') if '_booking_rate_override' not in data else None
    if override is not None:
        try:
            agreed = Decimal(str(override))
            if not agreed.is_finite() or not 0 < agreed <= 10000000 or agreed * 100 != (agreed * 100).to_integral_value(): raise ValueError()
        except (ValueError, InvalidOperation):
            raise HTTPException(422, 'Enter a positive room rate with at most two decimal places.') from None
        nightly = [row | {'configuredRate': row['rate'], 'rate': float(agreed), 'rateOverride': True} for row in nightly]
    extra_total = sum((Decimal(str(row['extraPersonPrice'])) * extra_guests for row in nightly), Decimal('0'))
    effective_base = sum((Decimal(str(row['rate'])) for row in nightly), Decimal('0'))
    total = (effective_base + extra_total + adjustment).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    if total < 0: raise HTTPException(422, 'The adjusted room charge cannot be negative.')
    applied = [row for row in nightly if row['ruleId']]
    result = {'source': source, 'sourceId': source_id, 'nights': nights, 'nightlyRate': float(amount), 'nightlyRates': nightly,
              'roomTotal': float(total), 'baseRoomTotal': float(effective_base), 'manualAdjustment': float(adjustment),
              'adjustmentReason': reason, 'currency': kind.currency, 'adjustmentsApplied': bool(applied),
              'enabledRulesNotApplied': max(0, len(rules)-len({row['ruleId'] for row in applied})),
              'notice': 'Effective nightly rates use the highest-priority matching rule; narrower date ranges win ties. Meals and tax are separate.'}
    if booking_override:
        result.update(source='booking_override', sourceId=data['_coupon_booking_id'], rateOverride=booking_override,
                      enabledRulesNotApplied=len(rules))
    if override is not None:
        result.update(configuredNightlyRate=float(amount), nightlyRate=float(agreed), nightlyRateOverride=float(agreed),
                      rateBasis='agreed-nightly-rate', rateOverride={'nightlyRate': float(agreed), 'reason': 'Agreed at booking creation'})
    extra_rates = {row['extraPersonPrice'] for row in nightly}
    result.update(guests=guests,includedGuests=included,extraGuests=extra_guests,extraPersonNightlyRate=next(iter(extra_rates)) if len(extra_rates)==1 else None,extraOccupancyTotal=float(extra_total),notice='Room charge includes any extra-guest nightly charges. Meals and tax are separate.')
    quantity = data.get('meal_quantity')
    if quantity is not None and (type(quantity) is not int or not 0 <= quantity <= 10000):
        raise HTTPException(422, 'Meal quantity must be a whole number from 0 to 10,000.')
    if quantity and not data.get('meal_plan_id'):
        raise HTTPException(422, 'Select a meal plan for a positive meal quantity.')
    result['mealQuantityMode'] = 'occupancy' if quantity is None else 'explicit'
    quantity = (guests if data.get('meal_plan_id') else 0) if quantity is None else quantity
    result.update(mealQuantity=quantity, mealRateUnit='person-night', occupancyBasis='configured' if kind.default_occupancy is not None else 'legacy-max-fallback')
    meal_total = Decimal(0)
    if data.get('meal_plan_id'):
        from app.services.kalp_hotel.meal_plans import require_active
        meal = await require_active(db_name, data['meal_plan_id'])
        meal_rate = Decimal(str(meal.price_per_person_per_night))
        if not meal_rate.is_finite() or meal_rate < 0 or meal_rate.as_tuple().exponent < -2:
            raise HTTPException(422, 'Configure a finite meal price with at most two decimal places.')
        meal_total = (meal_rate * quantity * nights).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
        result.update(mealPlanId=str(meal.id),mealPlanCode=meal.code,mealPlanName=meal.name,mealNightlyRate=meal.price_per_person_per_night)
    from app.services.kalp_hotel.coupons import apply_discount
    discount = await apply_discount(db_name, data, result)
    if discount:
        result['coupon'] = discount
        total -= Decimal(str(discount['amount']))
        result['roomTotal'] = float(total)
    subtotal = total + meal_total
    tax_info = await compute_blueprint_tax(db_name, subtotal)
    result.update(
        mealTotal=float(meal_total),
        subtotalBeforeTax=tax_info["subtotalBeforeTax"],
        taxRate=tax_info["taxRate"],
        taxAmount=tax_info["taxAmount"],
        pricesIncludeTax=tax_info["pricesIncludeTax"],
        taxBreakdown=tax_info["taxBreakdown"],
        total=tax_info["totalWithTax"],
    )
    result['quoteHash'] = sha256(json.dumps({'property': property_identity(db_name), 'quote': result, 'dates': [data['check_in'], data['check_out']], 'room': str(data.get('room_number') or '').strip() or None}, sort_keys=True).encode()).hexdigest()
    return result


async def apply(db_name, data):
    if not data.get('apply_base_quote'):
        if data.get('meal_quantity') is not None or data.get('coupon_code') or data.get('nightly_rate_override') is not None:
            raise HTTPException(422, 'Calculate and accept a server quote for meal quantities or coupons.')
        return data
    result = await quote(db_name, data | {'_coupon_booking_id': data.get('id')})
    if data.get('base_quote_hash') != result['quoteHash']:
        raise HTTPException(409, 'Base rate or stay details changed. Calculate and review the quote again.')
    meal = Decimal(str(result['mealTotal'] if data.get('meal_plan_id') or data.get('meal_quantity') is not None else data.get('total_meal_cost') or 0))
    if not meal.is_finite() or meal < 0: raise HTTPException(422, 'Recorded meal charge is invalid.')
    tax_info = await compute_blueprint_tax(db_name, Decimal(str(result['roomTotal'])) + meal)
    return data | {
        'coupon_code': result.get('coupon', {}).get('code', ''),
        'currency': result['currency'],
        'total_room_cost': result['roomTotal'],
        'total_meal_cost': float(meal),
        'meal_plan_code': result.get('mealPlanCode', data.get('meal_plan_code', '')),
        'subtotal_before_tax': tax_info['subtotalBeforeTax'],
        'tax_rate': tax_info['taxRate'],
        'tax_amount': tax_info['taxAmount'],
        'prices_include_tax': tax_info['pricesIncludeTax'],
        'tax_breakdown': tax_info['taxBreakdown'],
        'grand_total': tax_info['totalWithTax'],
        'nights': result['nights'],
        'base_quote': result,
    }
