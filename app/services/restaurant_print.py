"""Escaped thermal documents projected from saved orders / canonical invoices."""
from html import escape
from decimal import Decimal
from datetime import UTC
from fastapi import HTTPException
from app.services.kalp_hotel import source_advances, mobile_operations as records
from app.services.billing_defaults import apply_billing_defaults


def thermal_html(document, width=80):
    if width not in (58, 80): raise HTTPException(422, 'Choose 58 mm or 80 mm paper.')
    e = lambda value: escape(str(value or ''), quote=True)
    brand = document['brand']
    logo = brand.get('logo_url', '')
    image = '<img alt="" src="'+e(logo)+'"/>' if logo.startswith(('data:image/png;base64,', 'data:image/jpeg;base64,', 'data:image/webp;base64,')) else ''
    amounts = bool(document.get('currency'))
    rows = ''.join('<tr><td>'+e(row['name'])+'<small>'+e(row.get('detail'))+'</small></td><td class="qty">'+e(row['quantity'])+'</td>'+('<td class="amount">'+e(row.get('amount'))+'</td>' if amounts else '')+'</tr>' for row in document['lines'])
    amount_heading = '<th class="amount">'+e(document.get('currency'))+'</th>' if amounts else ''
    totals = ''.join('<div class="total"><span>'+e(row['label'])+'</span><b>'+e(row['value'])+'</b></div>' for row in document.get('totals', []))
    signature = brand.get('signature') or {}
    signature_image = signature.get('imageData', '')
    signature_html = ('<section class="note"><img src="'+e(signature_image)+'" alt="Signature of '+e(signature.get('signerName'))+'"><small>'+e(signature.get('signerName'))+' · Authorized signatory</small></section>') if document.get('isInvoice') and signature.get('enabled') and signature_image.startswith('data:image/png;base64,') else ''
    return f'''<!doctype html><html><head><meta charset="utf-8"><meta name="kalp-thermal-width" content="{width}">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{e(document['title'])}</title>
<style>@page{{margin:0}}*{{box-sizing:border-box}}body{{margin:0;padding:4mm;width:{width}mm;color:#000;background:#fff;font:12px/1.4 Arial,sans-serif;overflow-wrap:anywhere}}h1{{font-size:18px;margin:2mm 0}}h2{{font-size:14px;margin:3mm 0}}header,.note{{text-align:center}}img{{max-width:35mm;max-height:18mm;object-fit:contain}}p{{margin:1mm 0}}small{{display:block;font-size:10px}}table{{width:100%;border-collapse:collapse;margin:3mm 0}}td,th{{padding:2mm 0;text-align:left;vertical-align:top;border-bottom:1px dashed #777}}.qty{{width:8mm;text-align:center}}.amount{{text-align:right;width:18mm}}.total{{display:flex;justify-content:space-between;gap:2mm;margin:1mm 0}}.note{{border-top:1px dashed #555;margin-top:3mm;padding-top:2mm;font-size:10px}}@media screen{{body{{margin:auto}}}}</style></head>
<body><header>{image}<h1>{e(brand.get('name'))}</h1><p>{e(brand.get('address_line1'))}</p><p>{e(brand.get('address_line2'))}</p><p>{e(brand.get('phone'))}</p>
<p>{e(brand.get('tax_label'))+' '+e(brand.get('tax_id')) if brand.get('tax_id') else ''}</p><h2>{e(document['title'])}</h2></header>
<p><b>{e(document['reference'])}</b></p><p>{e(document['date'])}</p><p>{e(document.get('context'))}</p><p>{e(document.get('customer'))}</p>
<table><thead><tr><th>Item</th><th class="qty">Qty</th>{amount_heading}</tr></thead><tbody>{rows}</tbody></table>{totals}
<p>{e(document.get('notes'))}</p>{signature_html}<p class="note">{e(document['notice'])}</p></body></html>'''


async def projection(name, identity, kind):
    row = await records.database(name)['hotel_service_orders'].find_one({'_id': identity, 'lines.kind': 'kitchen', **records.OPERATIONAL})
    if not row: raise HTTPException(404, 'Restaurant order not found in this business.')
    context = ' · '.join(filter(None, [row.get('areaName'), row.get('tableName'), 'Room '+str(row['room']) if row.get('room') else row.get('target'), row.get('source', 'direct').title(), row.get('externalReference')]))
    if kind == 'invoice':
        doc = await records.database(name)['hotel_invoices'].find_one({'_id': source_advances.invoice_id('kitchen', identity), 'status': 'issued'})
        if not doc: raise HTTPException(409, 'Issue this order’s invoice before printing an invoice. You can print an order slip now.')
        data = doc['data']; invoice = data['invoice']
        from app.services.kalp_hotel.charge_breakdown import breakdown
        payable = int(Decimal(str(invoice['totals']['total_payable'])) * 100)
        lines = [{'name': x['name'], 'quantity': x['qty'], 'detail': x.get('description'), 'amount': f"{Decimal(str(x['qty']))*Decimal(str(x['rate'])):.2f}"} for x in invoice['items']]
        totals = [{'label': x['label'], 'value': f"{x['amountMinor']/100:.2f}"} for x in breakdown(doc, payable)]
        totals.append({'label': 'Total', 'value': f'{payable/100:.2f}'})
        return {'title': 'Invoice', 'isInvoice': True, 'reference': doc['number'], 'date': invoice['date'], 'brand': data['business'], 'currency': data['currency']['code'],
                'context': context, 'customer': invoice['client']['name'], 'lines': lines, 'totals': totals, 'notes': '',
                'notice': 'Issued invoice. Payment status is recorded separately.'}
    brand_data = await apply_billing_defaults(records.database(name), {'business': {}, 'theme': {}})
    brand = brand_data['business']
    if not brand.get('name'): raise HTTPException(422, 'Save the business name in Business profile before printing.')
    from app.services.kalp_hotel.mobile_metrics import timezone
    _, zone = await timezone(name)
    created = row.get('createdAt')
    if hasattr(created, 'tzinfo') and created.tzinfo is None: created = created.replace(tzinfo=UTC)
    date = created.astimezone(zone).strftime('%d %b %Y, %I:%M %p') if hasattr(created, 'astimezone') else str(created or '')
    return {'title': 'Restaurant order slip', 'reference': row['reference'], 'date': date, 'brand': brand, 'currency': '',
            'context': context, 'customer': row.get('guest', ''), 'notes': row.get('notes', ''),
            'lines': [{'name': x['name'], 'quantity': x['quantity'], 'detail': x['unit']} for x in row['lines'] if x['kind'] == 'kitchen'],
            'notice': 'Order slip only — not an invoice or payment receipt.'}
