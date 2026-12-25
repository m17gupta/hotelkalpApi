"""Business-list filters use canonical pack codes, not team/account roles."""
import re
from app.services.platform import normalize_vertical_pack

LABELS = {'commerce': 'E-commerce', 'hotel': 'Hotel', 'travel': 'Travel', 'cms': 'Business Portfolio'}


def vertical_codes(value):
    normalized = normalize_vertical_pack(value or '').replace('business portfolio', 'portfolio').replace('real estate', 'real_estate')
    # Retain canonical legacy label mappings before splitting composed packs.
    parts = re.split(r'[,;\s\[\]"\']+', normalized)
    aliases = {'hospitality': 'hotel', 'e-commerce': 'commerce', 'website': 'cms', 'general': 'cms', 'real-estate': 'real_estate'}
    # This legacy mobile filter keeps its wire value for installed clients.
    codes = {aliases.get(part, normalize_vertical_pack(part)) for part in parts if part}
    codes = {'cms' if code in {'portfolio', 'business_portfolio'} else code for code in codes}
    if 'real_estate' in codes:
        codes.discard('cms')
    return codes


def vertical_options(values):
    codes = set(LABELS)
    for value in values:
        codes.update(vertical_codes(value))
    return [{'value': code, 'label': LABELS.get(code, code.replace('_', ' ').replace('-', ' ').title())}
            for code in sorted(codes, key=lambda code: LABELS.get(code, code))]
