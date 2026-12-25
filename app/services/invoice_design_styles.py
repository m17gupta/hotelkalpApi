"""Code-owned invoice presentation presets; they never decide financial values."""
from copy import deepcopy


STYLES = (
    ('sleek', 'Sleek', 'Crisp blue ink, open space and precise details.', '#244f85', '#f2f6fb', '#16283d', '#526177', '#d5dfeb'),
    ('minimal', 'Minimal', 'Quiet charcoal, fine lines and a clean paper finish.', '#343d49', '#f5f6f7', '#202630', '#58616c', '#dce0e5'),
    ('business', 'Business', 'Deep green and soft sage for a confident business identity.', '#285c4b', '#f1f6f2', '#20382f', '#53675e', '#d7e2da'),
    ('creative', 'Creative', 'Plum and warm blush with restrained colour accents.', '#70445e', '#faf3f6', '#3b2836', '#71616a', '#e8dbe2'),
)


def design_styles():
    rows = [{'id': 'template', 'name': 'Current template', 'description': 'Keep each selected layout and its original palette.'}]
    for key, name, description, accent, soft, ink, muted, border in STYLES:
        rows.append({'id': key, 'name': name, 'description': description,
                     'colors': {'accent': accent, 'accent_hover': accent, 'bg_surface': '#ffffff',
                                'bg_primary': soft, 'bg_elevated': soft, 'text_primary': ink,
                                'text_secondary': muted, 'text_muted': muted, 'border': border, 'border_light': border},
                     'templates': {kind: f'default:invoice-{kind}:{key}:v7' for kind in ('general', 'hotel', 'food')}})
    return rows


def design_colors(style):
    return deepcopy(next((row['colors'] for row in design_styles() if row['id'] == style and 'colors' in row), {}))


def invoice_design_defaults(references, sources, compile_document):
    """Blank seeds are safe to clone; synthetic content exists only in previews."""
    import hashlib
    import json
    rows = []
    families = {'general': 'invoice-commerce', 'hotel': 'invoice-hotel', 'food': 'invoice-food'}
    labels = {'general': 'Business & ecommerce invoice', 'hotel': 'Booking invoice', 'food': 'Restaurant invoice'}
    for style in design_styles()[1:]:
        for kind, family in families.items():
            row = deepcopy(next(item for item in references if item['meta']['family'] == family and item['meta']['theme'] == 'light'))
            row['id'] = style['templates'][kind]
            row['name'] = f"{labels[kind]} · {style['name']}"
            row['html'] = sources['v7/invoice.html']
            row['data']['theme'].update(style['colors'], font_heading='Arial, sans-serif', font_body='Arial, sans-serif')
            row['data']['business']['signature'] = {'enabled': False, 'signerName': '', 'imageData': ''}
            row['meta'].update(sourceTemplateId=row['id'], sourceVersion='7.0.0', theme=style['id'],
                               supportsPaymentSnapshot=True, supportsBillingRecipient=True, supportsSignature=True)
            checksum = hashlib.sha256(json.dumps({'html': row['html'], 'base': sources['v7/base.html'], 'data': row['data']}, sort_keys=True).encode()).hexdigest()
            row['meta']['sourceChecksum'] = 'sha256:' + checksum
            fixture = deepcopy(row['data'])
            fixture['business'].update(name='Sample Business', address_line1='Sample business address', email='hello@example.com')
            invoice = fixture['invoice']
            invoice.update(number='SAMPLE — NOT ISSUED', badge_text='SAMPLE INVOICE', date='2026-12-06')
            invoice['client']['name'] = 'Sample customer'
            invoice['items'][0].update(name='Room charges' if kind == 'hotel' else 'Seasonal meal' if kind == 'food' else 'Sample product', qty=1, rate=100)
            row['previewHtml'] = compile_document(row['html'], fixture)
            rows.append(row)
    return rows
