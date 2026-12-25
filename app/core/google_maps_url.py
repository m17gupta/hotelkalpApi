"""Validate pasted Google place links without fetching third-party pages."""
from urllib.parse import urlsplit
import re

GOOGLE_DOMAINS = {'google.com', 'google.co.in', 'google.in', 'google.co.uk', 'google.com.au', 'google.co.nz', 'google.ca', 'google.de', 'google.fr', 'google.es', 'google.it', 'google.co.jp', 'google.jp', 'google.ae', 'google.sg', 'google.com.sg', 'google.com.my'}


def google_maps_url(value: str | None) -> str:
    value = (value or '').strip()
    if not value:
        return ''
    if len(value) > 2000 or re.search(r'[\s\\\x00-\x1f]', value):
        raise ValueError('Paste a valid Google Maps place link.')
    try:
        url = urlsplit(value)
        host = (url.hostname or '').lower()
        valid = url.scheme == 'https' and not url.username and not url.password and url.port in (None, 443)
        path = url.path
        if host == 'maps.app.goo.gl':
            valid = valid and len(path.strip('/')) > 0
        elif host == 'goo.gl':
            valid = valid and path.startswith('/maps/') and len(path) > 6
        elif host == 'g.co':
            valid = valid and path.startswith('/kgs/') and len(path) > 5
        elif host == 'maps.google.com':
            valid = valid and (path in ('', '/') or path == '/maps' or path.startswith('/maps/'))
        elif host.removeprefix('www.') in GOOGLE_DOMAINS:
            valid = valid and (path in ('/maps', '/search') or path.startswith('/maps/'))
        else:
            valid = False
        if not valid:
            raise ValueError('Paste a Google Maps or Google business place link using HTTPS.')
    except (ValueError, AttributeError):
        raise ValueError('Paste a valid Google Maps place link using HTTPS.') from None
    return value
