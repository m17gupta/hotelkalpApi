"""Versioned reference families in the canonical document catalog.

Source data is blank/zero-valued. Card previews use synthetic examples only;
cloning never copies preview customer names, prices or document numbers.
"""
from copy import deepcopy
import hashlib
import json

FAMILIES = (
    ('proposal', 'proposal', 'Business proposal', None),
    ('invoice-commerce', 'invoice', 'E-commerce invoice', 'general'),
    ('invoice-hotel', 'invoice', 'Hotel guest invoice', 'hotel'),
    ('invoice-folio', 'invoice', 'Hotel folio', 'hotel'),
    ('invoice-food', 'invoice', 'Food invoice', 'food'),
    ('letterhead', 'letterhead', 'Business letterhead', None),
    ('email-template', 'email-template', 'Business email', None),
    ('email-signature', 'email-signature', 'Business signature', None),
)

def reference_defaults(root, themes, sources, compile_document):
    seed = json.loads((root / 'v5/data.json').read_text(encoding='utf-8'))
    result = []
    for theme in ('light', 'dark'):
        for family, kind, name, billing_kind in FAMILIES:
            key = {'email-template':'email', 'email-signature':'signature'}.get(kind, kind)
            data = {field:deepcopy(seed[field]) for field in ('business','currency',key)}
            data['theme'] = deepcopy(themes[theme])
            if billing_kind:
                data['invoice']['billing_kind'] = billing_kind
                if billing_kind == 'hotel':
                    data['invoice']['stay'] = {'guest_name':'','check_in':'','check_out':'','guests':1,'plan':'','registration_number':''}
                    data['invoice']['items'][0].update(date_range='',room='',occupancy='',nights=1)
                if family == 'invoice-folio': data['invoice']['layout'] = 'folio'
            fixture = deepcopy(data)
            fixture['business']['logo_url'] = json.loads((root / 'v1/sample.json').read_text(encoding='utf-8'))['business']['logo_url']
            fixture['business'].update(name='Sample Business',tagline='Illustrative preview • Replace with your business details',email='hello@example.com',phone='+00 000 000 0000',address_line1='Sample business address',address_line2='Example City',website='example.com')
            if billing_kind:
                value = fixture['invoice']
                value.update(number='SAMPLE — NOT ISSUED',date='2026-11-03',due_date='2026-12-03',po_reference='SAMPLE-ORDER',badge_text='SAMPLE INVOICE')
                value['client'].update(name='Sample Client',address_line1='Illustrative customer address',address_line2='Example City')
                value['items'][0].update(name='Deluxe room' if billing_kind=='hotel' else 'Seasonal meal' if billing_kind=='food' else 'Sample product',description='Illustrative line item for layout review',qty=1,rate=2500 if billing_kind=='hotel' else 450,sku='SAMPLE-01')
                if billing_kind=='hotel':
                    value['stay'].update(guest_name='Sample Guest',check_in='2026-11-03',check_out='2026-11-05',guests=2,plan='Room only')
                    value['items'][0].update(date_range='03–05 Nov 2026',room='101',occupancy='Double',nights=2)
            elif kind=='proposal':
                fixture[key].update(heading='A thoughtful plan for your next chapter',project='Sample project',date='2026-11-03',valid_until='2026-12-03')
                fixture[key]['client']['name']='Sample Client'
            elif kind=='letterhead': fixture[key]['recipient']['name']='Sample Recipient'
            elif kind=='email-signature': fixture[key].update(email='person@example.com',phone='+00 000 000 0000')
            html = sources['v5/invoice-folio.html' if family == 'invoice-folio' else f'v5/{kind}.html']
            identifier = f'default:{family}:{theme}:v5'
            checksum = hashlib.sha256(json.dumps({'source':html,'dependencies':{key:value for key,value in sources.items() if key.startswith('v5/')},'data':data},sort_keys=True).encode()).hexdigest()
            result.append({'id':identifier,'name':f'{name} · {theme.title()} · Reference','html':html,'data':data,'type':'type-main','category':'main','createdAt':0,
                'meta':{'engine':'jinja2','defaultTemplate':True,'sourceTemplateId':identifier,'sourceVersion':'5.0.0','sourceChecksum':'sha256:'+checksum,'documentKind':kind,'billingKind':billing_kind,'family':family,'theme':theme,'sampleData':False,'previewIsSample':True,'supportsLabelledTaxes':bool(billing_kind)},
                'previewHtml':compile_document(html,fixture)})
    return result
