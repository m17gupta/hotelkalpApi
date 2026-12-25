"""Private, business-scoped website working drafts. No public release is changed.

Uses the shared VerticalWebsiteDocument contract so this working copy can be
reviewed in the canonical theme editor before the normal publishing process.
"""
from datetime import UTC, datetime
from hashlib import sha256
import json
from copy import deepcopy

from fastapi import HTTPException
from app.services.kalp_hotel.business_compatibility import singleton_record
from pymongo.errors import DuplicateKeyError

from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database, property_identity
from app.repositories.kalp_hotel import room_types
from app.services.kalp_hotel import hotel_settings, gallery, nearby_places, room_type_options, amenity_options
from app.services.theme_creator import safe_url
from app.services.vertical_websites import validate_website
from app.core.google_maps_url import google_maps_url

THEMES = {'hotel-resort', 'hotel-city', 'hotel-boutique'}
COLLECTION = 'hotel_website_drafts'


def text(value, limit=180):
    return str(value or '').strip()[:limit]


def image(value):
    value = text(value, 1000)
    try:
        safe_url(value, image=True)
        return value
    except HTTPException:
        return ''


def item(identity, title, body='', photo=''):
    return {'id': 'item-' + sha256(str(identity).encode()).hexdigest()[:16],
            'title': text(title, 160), 'body': text(body, 2000), 'image': image(photo),
            'price': '', 'link': {'label': 'Enquire', 'href': '/contact'}}


def section(identity, kind, title, body='', photo='', items=None, href='/contact', label='Enquire about a stay'):
    return {'id': identity, 'type': kind, 'enabled': True, 'eyebrow': '',
            'title': text(title), 'body': text(body, 4000), 'image': image(photo),
            'items': (items or [])[:24], 'link': {'label': label, 'href': href}}


def nearby_section(places):
    rows = []
    for index, place in enumerate(places):
        if place.get('isTest') or place.get('sampleData'):
            continue
        row = item(place.get('id', index), place['name'], place.get('description'), place.get('image'))
        row['category'] = place.get('category') if place.get('category') in {'transport','hospital','education','shopping','attraction','park','venue','residential_area','other'} else 'other'
        row['distance'] = text(place.get('distance'), 80)
        try:
            href = google_maps_url(place.get('googleMapsUrl'))
        except ValueError:
            href = ''
        row['link'] = {'label': 'View on Google Maps', 'href': href}
        rows.append(row)
    return section('nearby', 'nearby', 'Around the hotel', items=rows)


async def project_nearby(session, document):
    """Catalogue owns the nearby cards; preserve all other draft edits and visibility."""
    document = deepcopy(document)
    home = next(page for page in document['pages'] if page['slug'] == '/')
    places = await nearby_places.list_all(session.tenant_db_name)
    projected = nearby_section(places)
    current = next((value for value in home['sections'] if value['id'] == 'nearby'), None)
    if current:
        current.update(type='nearby', items=projected['items'])
    elif projected['items']:
        home['sections'].insert(max(0, len(home['sections']) - 1), projected)
    return document


async def generated(session):
    name = session.tenant_db_name
    profile = await hotel_settings.get_first(name) or {}
    active = set((await room_type_options.snapshot(name))['activeRoomTypeIds'])
    kinds = [row for row in await room_types.list_all(name) if str(row.id) in active]
    photos = await gallery.list_all(name)
    amenities = await amenity_options.options(name, kind='hotel', active_only=True)
    places = await nearby_places.list_all(name)
    rooms = [item(row.id, row.name,
                  ' · '.join(part for part in [row.room_category, row.bed_type, row.view] if part),
                  next((image(url) for url in row.images if image(url)), '')) for row in kinds]
    gallery_items = [item(row.get('id', i), row.get('label') or 'Hotel gallery', photo=row.get('url'))
                     for i, row in enumerate(photos) if image(row.get('url'))]
    hero_image = next((row['image'] for row in gallery_items), '') or next((row['image'] for row in rooms if row['image']), '')
    brand = {'name': text(profile.get('name') or session.tenant_slug, 80),
             'tagline': text(profile.get('shortDescription') or profile.get('short_description')),
             'address': text(profile.get('address'), 300), 'email': text(profile.get('email')),
             'phone': text(profile.get('phone') or profile.get('contactNumber'), 50)}
    home = [section('hero', 'hero', brand['name'], brand['tagline'], hero_image, href='/rooms', label='Explore rooms'),
            section('rooms', 'offerings', 'Find your room', items=rooms)]
    if amenities:
        home.append(section('amenities', 'features', 'During your stay', items=[item(row['value'], row['label']) for row in amenities]))
    if gallery_items:
        home.append(section('gallery', 'gallery', 'A closer look', items=gallery_items))
    if places:
        home.append(nearby_section(places))
    home.append(section('contact', 'cta', 'Plan your stay', brand['address']))
    document = {'schemaVersion': 1, 'starterKey': 'hotel', 'themeRevisionId': 'hotel-resort', 'contentReviewed': False,
                'brand': brand, 'navigation': [{'label': 'Home', 'href': '/'}, {'label': 'Rooms', 'href': '/rooms'}, {'label': 'Enquire', 'href': '/contact'}],
                'footer': {'title': brand['name'], 'text': brand['address']},
                'features': {'catalogue': False, 'cart': False, 'payments': False, 'availability': False, 'enquiries': False},
                'pages': [
                    {'id': 'home', 'slug': '/', 'title': brand['name'], 'seoDescription': brand['tagline'], 'sections': home},
                    {'id': 'rooms', 'slug': '/rooms', 'title': 'Rooms', 'seoDescription': text('Rooms at ' + brand['name'], 300),
                     'sections': [section('rooms', 'offerings', 'Rooms & suites', items=rooms), section('enquire', 'cta', 'Make room for your next stay')]},
                    {'id': 'contact', 'slug': '/contact', 'title': 'Enquire', 'seoDescription': text('Contact ' + brand['name'], 300),
                     'sections': [section('contact', 'contact', 'Plan your stay', brand['address'])]},
                ]}
    return {'document': validate_website(document), 'revision': 0, 'source': 'business-data',
            'generatedAt': datetime.now(UTC).isoformat(), 'stage': 'draft', 'publishable': False,
            'importCounts': {'rooms': len(rooms), 'amenities': len(amenities), 'gallery': len(gallery_items), 'nearby': len(places)},
            'sectionItemLimit': 24}


def collection(session):
    return get_hotel_database(get_settings(), database_name=session.tenant_db_name)[COLLECTION]


def response(row):
    return {'document': row['document'], 'revision': row['revision'], 'source': 'saved-draft',
            'stage': 'draft', 'publishable': False, 'savedAt': row['updatedAt'].isoformat()}


async def read(session):
    row = await singleton_record(collection(session), property_identity(session.tenant_db_name))
    if not row:
        return await generated(session)
    result = response(row)
    result['document'] = await project_nearby(session, result['document'])
    return result


async def save(session, value, expected_revision):
    document = validate_website(await project_nearby(session, value))
    if document['starterKey'] != 'hotel' or document['themeRevisionId'] not in THEMES:
        raise HTTPException(422, 'Choose a Hotel preview theme.')
    if any(document['features'].values()):
        raise HTTPException(422, 'Preview drafts cannot activate booking, payment or form connections.')
    form_ids = {(section.get('references') or {}).get('formId') for page in document['pages'] for section in page['sections']} - {None}
    if form_ids:
        from app.repositories.forms import get_form
        for form_id in form_ids:
            if not await get_form(session.tenant_db_name, form_id):
                raise HTTPException(422, 'Choose an existing form from this business.')
    checksum = sha256(json.dumps(document, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    now = datetime.now(UTC)
    record = {'document': document, 'revision': expected_revision + 1, 'checksum': checksum,
              'updatedAt': now, 'updatedBy': session.user_id, 'tenantId': str(session.tenant_id),
              'stage': 'draft', 'publishable': False}
    identity = property_identity(session.tenant_db_name)
    table = collection(session)
    previous = await singleton_record(table, identity)
    if previous is not None:
        identity = previous['_id']
    try:
        if expected_revision == 0:
            if await table.find_one({'_id': identity}, {'_id': 1}):
                raise HTTPException(409, 'Website draft changed. Reload before saving.')
            await table.insert_one({'_id': identity, **record})
        else:
            result = await table.update_one({'_id': identity, 'revision': expected_revision}, {'$set': record})
            if not result.matched_count:
                raise HTTPException(409, 'Website draft changed. Reload before saving.')
    except DuplicateKeyError:
        raise HTTPException(409, 'Website draft changed. Reload before saving.') from None
    return response(record)
