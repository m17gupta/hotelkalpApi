"""Allowlisted Travel page snapshots for the existing publishing workflow."""
import hashlib
import json
from urllib.parse import quote
from app.services.kalp_hotel.website_projection import public_image


def project(package, hotels):
    days = []
    for day in sorted(package.get('itinerary_days', []), key=lambda row: row['day_number']):
        hotel = hotels.get(day.get('hotel_ref_id')) or {}
        binding = hotel.get('hotel_binding') or {}
        days.append({'day': day['day_number'], 'title': day.get('title', ''),
            'description': day.get('summary', ''), 'location': day.get('city', ''),
            'hotel': {'name': hotel.get('name') or hotel.get('hotelName', ''),
                'mode': binding.get('mode', 'catalogue_only'),
                'propertyId': binding.get('property_id') if binding.get('mode') == 'operated' else None} if hotel else None,
            'images': [url for url in day.get('images', []) if public_image(url)],
            'mealsIncluded': day.get('meals_included', [])})
    data = {'schemaVersion': 'kalp.travel.itinerary/v1', 'packageId': package['id'],
        'slug': package['slug'], 'title': package['title'], 'description': package.get('summary') or '',
        'destination': package['destination_city'], 'country': package.get('destination_country', ''),
        'days': package['duration_days'], 'currency': package['currency'],
        'indicativePriceMinor': package['base_price_minor'], 'pricingMode': 'indicative; request a dated quote',
        'bookingMode': 'enquiry', 'itinerary': days}
    checksum = 'sha256:' + hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return {'packageId': package['id'], 'sourceChecksum': checksum, 'published': False,
        'snapshot': {'title': package['title'], 'route_path': '/escape/' + quote(package['slug'], safe=''),
            'layout': 'catalog', 'blocks': [{'id': 'travel-itinerary', 'type': 'travel-itinerary', 'data': data}]}}
