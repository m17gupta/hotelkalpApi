"""Shared offline defaults; persisted merchant choices always take precedence."""
from copy import deepcopy

from app.services.errors import ValidationError
from app.services.commerce_store_settings import normalized_origin
from app.services.business_profile import profile_country


def default_manual_methods():
    return [
        {'id': 'cod', 'label': 'Cash on delivery', 'enabled': True},
        {'id': 'cash', 'label': 'Pay at pickup', 'enabled': True},
    ]


def effective_manual_methods(canonical, legacy):
    # An explicit empty list disables manual payments, including inherited ones.
    for config in (canonical, legacy):
        if 'manualMethods' in config:
            return deepcopy(config.get('manualMethods') or [])
    if any(row.get('enabled') for config in (canonical, legacy)
           for row in (config.get('providers') or config.get('gateways') or []) if isinstance(row, dict)):
        return []
    return default_manual_methods()


def fulfillment_policy(commerce):
    shipping = commerce.get('shipping') or {}
    legacy = commerce.get('shippingRegions') or {}
    local = {**(legacy.get('localFulfillment') or {}), **(shipping.get('localFulfillment') or {})}
    integrated = any(row.get('enabled') for row in [*(shipping.get('providers') or []), *((commerce.get('shippingProviders') or {}).get('providers') or [])] if isinstance(row, dict))
    pickup = local.get('localPickup', not integrated) is True
    delivery = shipping.get('enabled') is not False
    return {'pickup': pickup, 'delivery': delivery,
            'defaultFulfillmentMethod': 'pickup' if pickup and not integrated else 'delivery' if delivery else 'pickup'}


def pickup_location(blueprint, commerce):
    shipping = commerce.get('shipping') or {}
    business = blueprint.get('business') or {}
    reference = shipping.get('originLocationRef')
    if reference and reference != 'business-contact':
        location = next((row for row in business.get('locations') or [] if str(row.get('id') or row.get('key')) == reference), None)
        raw = (location.get('address') or location) if location else None
    elif not reference and (shipping.get('origin') or shipping.get('shipFrom')):
        raw = shipping.get('origin') or shipping.get('shipFrom')
    else:
        raw = {**(business.get('contact') or {}), 'name': business.get('name') or '',
               'countryCode': profile_country(business, blueprint.get('localization') or {})}
    try:
        address = normalized_origin(raw)
    except ValidationError:
        raise ValidationError('Complete the pickup location in Business profile or E-commerce shipping origin: street, city, postal code and country are required.') from None
    # Only public address/contact fields, never arbitrary origin configuration.
    return {key: address.get(key) or '' for key in ('name', 'line1', 'line2', 'city', 'state', 'postalCode', 'countryCode', 'phone')}


async def order_options(db, *, session=None):
    from app.services.commerce_checkout import _commerce_config
    from app.repositories.commerce.provider import manual_payment_methods
    commerce = await _commerce_config(db.name, session=session)
    policy = fulfillment_policy(commerce)
    location, error = None, ''
    if policy['pickup']:
        blueprint = await db['business_blueprints_v2'].find_one({}, session=session) or {}
        try: location = pickup_location(blueprint, commerce)
        except ValidationError as exc: error = str(exc)
    methods = [dict(id=row['id'], name=row.get('label') or row['id']) for row in await manual_payment_methods(db.name, session=session)
               if isinstance(row, dict) and row.get('id') and row.get('enabled') is True]
    return {**policy, 'fulfillmentMethods': [{'id': key, 'name': name} for key, name in [('pickup', 'Self pickup'), ('delivery', 'Delivery')] if policy[key]],
            'paymentMethods': methods, 'pickupLocation': location, 'pickupError': error,
            'defaultPaymentMethods': {key: next((row['id'] for row in methods if row['id'] == preferred), methods[0]['id'] if methods else None)
                                      for key, preferred in [('pickup', 'cash'), ('delivery', 'cod')]}}


async def resolve_fulfillment(db, payload, *, contact=None, session=None):
    options = await order_options(db, session=session)
    # Old address-bearing clients continue to request delivery.
    method = payload.get('fulfillmentMethod') or ('delivery' if payload.get('shippingAddress') or payload.get('shippingAddressId') else options['defaultFulfillmentMethod'])
    if method not in {'pickup', 'delivery'} or not options.get(method):
        raise ValidationError('This fulfillment method is disabled. Choose an available method or update E-commerce settings.')
    if method == 'delivery':
        return {'fulfillmentMethod': method, 'pickupLocation': None, 'pickupContact': None}
    if options['pickupError']: raise ValidationError(options['pickupError'])
    if payload.get('shippingRateId'): raise ValidationError('Self pickup does not use a courier rate. Review the pickup order again.')
    contact = contact or payload.get('pickupContact') or {}
    if not str(contact.get('name') or '').strip() or not (str(contact.get('phone') or '').strip() or str(contact.get('email') or payload.get('email') or '').strip()):
        raise ValidationError('Provide a pickup contact name and phone or email.')
    return {'fulfillmentMethod': method, 'pickupLocation': options['pickupLocation'],
            'pickupContact': {key: str(contact.get(key) or payload.get(key) or '').strip() for key in ('name', 'phone', 'email')}}


async def validate_payment(db_name, method, tenant_id):
    from app.repositories.commerce.provider import is_enabled_manual_payment_method, get_provider_details, _db
    from app.services.features.resolver import resolve_effective_features
    from app.services.features.registry import FEATURE_COD_PAYMENT, FEATURE_ONLINE_PAYMENTS
    manual = await is_enabled_manual_payment_method(db_name, method)
    if method in {'cod', 'cash_on_delivery', 'cash', 'manual', 'bank_transfer'} and not manual:
        raise ValidationError('This offline payment method is disabled. Choose an enabled payment method.')
    blueprint = await _db(db_name)['business_blueprints_v2'].find_one({}) or {}
    features = resolve_effective_features(blueprint, tenant_id=tenant_id, bypass_cache=True)['effectiveMap']
    if not features.get(FEATURE_COD_PAYMENT if manual else FEATURE_ONLINE_PAYMENTS):
        raise ValidationError('This payment method is disabled for this store.')
    if not manual:
        provider = await get_provider_details(db_name, method)
        if not provider or not provider.get('enabled'):
            raise ValidationError('Choose an enabled payment provider.')
    return manual and method in {'cod', 'cash_on_delivery', 'cash'}
