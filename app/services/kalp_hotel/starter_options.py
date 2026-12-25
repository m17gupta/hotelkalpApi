"""Additive starter configuration. No physical inventory, prices or business claims."""
from copy import deepcopy

ROOM_CATEGORIES = ('Standard', 'Deluxe', 'Executive', 'Suite')
BOOKING_SOURCES = ('Walk-in', 'Phone', 'Website')

def starter_sections(sections):
    result = {key: deepcopy(sections.get(key, [])) for key in ('roomTypes', 'bookingSources')}
    for section, labels, field in [('roomTypes', ROOM_CATEGORIES, 'room_name'), ('bookingSources', BOOKING_SOURCES, 'name')]:
        known = {str(row.get(field) or row.get('roomName') or '').strip().casefold() for row in result[section]}
        for label in labels:
            if label.casefold() not in known:
                result[section].append({'key': 'starter-v1-'+label.lower().replace(' ', '-'), field: label, **({'max_occupancy': 2, 'base_price': 0} if section == 'roomTypes' else {'active': True, 'category': 'Direct'})})
    return result
