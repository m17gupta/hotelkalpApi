"""Canonical store configuration and safe public gateway setup metadata."""
from copy import deepcopy
from fnmatch import fnmatchcase
from app.services.business_profile import COUNTRIES, CURRENCIES, profile_country
from app.services.errors import ValidationError

PAYMENTS = {'stripe': 'Stripe', 'razorpay': 'Razorpay', 'paypal': 'PayPal', 'authorizenet': 'Authorize.Net'}
SHIPPING = {'shipstation': 'ShipStation', 'easyship': 'Easyship', 'ups': 'UPS', 'usps': 'USPS', 'indiapost': 'India Post'}
# The existing checkout stores hundredths. Limit new flat-rate configuration
# until its entire money pipeline supports other ISO minor-unit exponents.
FLAT_RATE_CURRENCIES = {'USD','INR','EUR','GBP','CAD','AUD','NZD','AED','SGD','CHF'}

def provider_key(value):
    key = str(value or '').lower().strip()
    return {'authorize_net':'authorizenet','authorize.net':'authorizenet','india-post':'indiapost'}.get(key,key)

def normalized_origin(value):
    if not isinstance(value, dict): raise ValidationError('Set a shipping origin in E-commerce settings before requesting carrier rates or labels.')
    result = {**value, 'line1': value.get('line1') or value.get('addressLine1') or value.get('street'),
        'line2':value.get('line2') or value.get('addressLine2') or '',
        'postalCode':value.get('postalCode') or value.get('zipCode'),
        'countryCode':str(value.get('countryCode') or value.get('country') or '').upper()}
    if result['countryCode'] not in COUNTRIES or any(not str(result.get(key) or '').strip() for key in ('line1','city','postalCode')):
        raise ValidationError('Shipping origin needs a street, city, postal code and valid country in E-commerce settings.')
    if any(result.get(key) is not None and (not isinstance(result[key],str) or len(result[key])>255) for key in ('name','line1','line2','city','state','postalCode','phone')):
        raise ValidationError('Shipping origin fields must be text of at most 255 characters.')
    return result

async def resolve_shipping_origin(database, config):
    reference = config.get('originLocationRef')
    if reference:
        document = await database['business_blueprints_v2'].find_one({'document_key':'blueprint'}) or await database['business_blueprints_v2'].find_one({}) or {}
        business = document.get('business') or {}
        if reference == 'business-contact':
            contact = deepcopy(business.get('contact') or {})
            contact['name'] = business.get('name') or ''
            contact['countryCode'] = profile_country(business, document.get('localization') or {})
            return normalized_origin(contact)
        location = next((row for row in business.get('locations') or [] if str(row.get('id') or row.get('key')) == reference), None)
        return normalized_origin(location.get('address') if location and isinstance(location.get('address'),dict) else location)
    return normalized_origin(config.get('origin') or config.get('shipFrom'))

def enforce_destinations(config, address):
    country = str(address.get('countryCode') or address.get('country') or '').upper()
    store, shipping = config.get('store') or {}, config.get('shipping') or {}
    if store.get('sellingDestinations') == 'specific' and country not in store.get('sellingCountries',[]):
        raise ValidationError('This store does not sell to the selected destination country.')
    if shipping.get('destinations') == 'specific' and country not in shipping.get('destinationCountries',[]):
        raise ValidationError('This store does not ship to the selected destination country.')

def zone_amount(shipping, address, currency):
    zones = shipping.get('zones') or []
    if not zones: return None
    country = str(address.get('countryCode') or address.get('country') or '').upper()
    state = str(address.get('state') or '').strip().casefold()
    postal = str(address.get('postalCode') or address.get('zipCode') or '').replace(' ','').upper()
    for row in zones:
        if row.get('enabled') is False: continue
        if row.get('countries') and country not in row['countries']: continue
        if row.get('states') and state not in [value.casefold() for value in row['states']]: continue
        if row.get('postcodes') and not any(fnmatchcase(postal,value.replace(' ','').upper()) for value in row['postcodes']): continue
        if row.get('method') == 'free': return 0, row['id']
        if currency not in FLAT_RATE_CURRENCIES: raise ValidationError('Flat shipping rates are not supported for this currency yet. Configure free shipping or a supported currency rate.')
        if row.get('currency') != currency: raise ValidationError('The matching shipping zone has no rate in this checkout currency. Configure a matching rate without converting historical prices.')
        return int(row['amountMinor']), row['id']
    raise ValidationError('No enabled shipping zone matches this address.')

def gateway_metadata(kind, rows, country, currency, origin_country=None):
    from app.services.commerce_gateway_credentials import credential_fields
    from app.services.commerce_gateway_eligibility import assess
    from app.services.commerce_connection_verification import SUPPORTED, current_verification
    catalog = PAYMENTS if kind == 'payments' else SHIPPING
    by_key = {provider_key(row.get('provider') or row.get('providerKey') or row.get('id')):row for row in rows if isinstance(row,dict)}
    result=[]
    for key, name in catalog.items():
        row=by_key.get(key, {})
        credentials = bool(row.get('credentialRef') or any(row.get(field) for field in ('apiKey','apiToken','apiSecret','clientSecret','accessToken','password','transactionKey','username')))
        mode = str(row.get('mode') or ('test' if row.get('testMode',True) else 'live'))
        result.append({'id':key,'name':name,'configured':bool(row),'enabled':bool(row.get('enabled')),'mode':mode,
            'credentialConfigured':credentials,'verified':False,'status':'Not configured' if not row else 'Enabled · verification not recorded' if row.get('enabled') and credentials else 'Needs credentials' if not credentials else 'Disabled',
            'activationSupported':False})
        result[-1].update(assess(kind,key,country,currency,origin_country))
        result[-1]['credentialFields']=credential_fields(kind,key)
        result[-1]['credentialsStaged']=row.get('credentialState')=='staged'
        if row.get('credentialState')=='staged':
            result[-1].update(enabled=False,status='Credentials saved · awaiting verification')
        verification = current_verification(kind, key, mode, row)
        result[-1].update(verification=verification, verificationSupported=(kind,key) in SUPPORTED, activationSupported=(kind,key) in SUPPORTED,
                         verified=bool(verification and verification['status']=='verified'))
        if verification:
            state = {'verified':'Verified', 'failed':'Verification failed', 'unavailable':'Verification unavailable'}.get(verification['status'],'Awaiting verification')
            result[-1]['status'] = state + (' · Enabled' if result[-1]['enabled'] else ' · Disabled')
    return result
