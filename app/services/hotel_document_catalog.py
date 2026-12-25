"""Additive Hotel layouts for the canonical invoice-selection snapshot contract."""
from copy import deepcopy
import hashlib
import json


def hotel_document_defaults(reference_rows, sources, compile_document):
    rows = []
    for original in reference_rows:
        if original['meta'].get('billingKind') != 'hotel':
            continue
        row = deepcopy(original)
        family = row['meta']['family']
        row['id'] = row['id'].replace(':v5', ':v6')
        row['name'] = row['name'].replace('Reference', 'Payment review')
        row['html'] = sources['v6/invoice-folio.html' if family == 'invoice-folio' else 'v6/invoice.html']
        dependencies = {key:value for key,value in sources.items() if key.startswith('v6/')}
        checksum = hashlib.sha256(json.dumps({'source':row['html'], 'dependencies':dependencies, 'data':row['data']}, sort_keys=True).encode()).hexdigest()
        row['meta'].update(sourceTemplateId=row['id'], sourceVersion='6.0.0', sourceChecksum='sha256:'+checksum,
                           supportsPaymentSnapshot=True, supportsBillingRecipient=True)
        # Preview-only examples never enter the clone seed or financial stores.
        example = deepcopy(row['data'])
        example['business']['name'] = 'Sample Hotel'
        invoice = example['invoice']
        invoice.update(number='SAMPLE — NOT ISSUED', badge_text='SAMPLE PROFORMA', date='2026-11-03',
                       billing_recipient={'kind':'company'}, charge_basis='stay')
        invoice['client']['name'] = 'Sample Company'
        invoice['stay'].update(guest_name='Sample Guest', check_in='2026-11-03', check_out='2026-11-04')
        invoice['items'][0].update(name='Room charges', qty=1, nights=1, rate=100, sourceBookingReference='SAMPLE-BOOKING')
        invoice['tax']['enabled'] = False
        invoice['payment'] = {'asOf':'2026-11-03T12:00:00Z', 'status':'partially_paid', 'currency':example['currency']['code'],
                              'totalMinor':10000, 'paidMinor':2500, 'balanceMinor':7500, 'matchesDocumentCharges':True}
        row['previewHtml'] = compile_document(row['html'], example)
        rows.append(row)
    return rows
