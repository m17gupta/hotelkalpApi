"""Read-only public projection of canonical business facts; never owns a copy."""
import re
from urllib.parse import urlsplit
from app.services.business_profile import profile_country, profile_description


def public_url(value):
    if not isinstance(value, str) or len(value) > 1500 or any(ord(c) < 32 for c in value):
        return ''
    try:
        parsed = urlsplit(value)
        if parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password and parsed.hostname not in {'localhost', '127.0.0.1', '::1'}:
            return value
    except ValueError:
        pass
    return ''


def maps_url(value):
    value = public_url(value)
    if not value:
        return ''
    parsed = urlsplit(value)
    try:
        if parsed.port not in {None, 443}:
            return ''
    except ValueError:
        return ''
    if parsed.hostname in {'maps.app.goo.gl', 'maps.google.com'} and parsed.path not in {'', '/'}:
        return value
    if parsed.hostname in {'google.com', 'www.google.com', 'google.co.in', 'www.google.co.in', 'goo.gl'} and parsed.path.startswith('/maps'):
        return value
    return ''


def profile(database, tenant_id, fallback_name=''):
    document = database['business_blueprints_v2'].find_one({'tenant.id': str(tenant_id)}) or {}
    business = document.get('business') or {}
    contact = business.get('contact') or {}
    brand = business.get('brand') or {}
    locale = document.get('localization') or {}
    selection = brand.get('assetSelection')
    logo_id = None
    if isinstance(selection, dict):
        logo_id = selection.get('logoOnLightId') or selection.get('logoId')
    else:
        logos = (brand.get('brandSetting') or {}).get('logos') or brand.get('logos') or []
        logos = [logo for logo in logos if isinstance(logo, dict)]
        logo = next((logo for logo in logos if logo.get('isDefault') or logo.get('isPrimary')), logos[0] if len(logos) == 1 else {})
        url = public_url((brand.get('businessDna') or {}).get('logoUrl') or brand.get('logoUrl') or logo.get('url'))
        media = database['media'].find_one({'url': url}) if url else None
        logo_id = str(media['_id']) if media else None
    phone = re.sub(r'[^+0-9]', '', str(contact.get('phone') or ''))
    if not re.fullmatch(r'\+?[0-9]{5,20}', phone):
        phone = ''
    return {'name': str(business.get('name') or fallback_name)[:120],
        'description': profile_description(business),
        'address': ', '.join(str(contact[key]).strip() for key in ('addressLine1', 'addressLine2', 'city', 'state', 'postalCode', 'country') if contact.get(key))[:300],
        'phone': phone, 'website': public_url(contact.get('website') or business.get('website')),
        'googleMapsUrl': maps_url(contact.get('googleMapsUrl') or contact.get('mapUrl')),
        'logoMediaId': logo_id, 'timezone': locale.get('timezone') or '',
        'countryCode': profile_country(business, locale).lower() or None,
        'profileRevision': (document.get('metadata') or {}).get('blueprintVersion')}
