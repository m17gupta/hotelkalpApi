"""Travel invoices use the shared HTML compiler and durable invoice series."""
from copy import deepcopy
from datetime import datetime, UTC
from hashlib import sha256
import json
from fastapi import HTTPException
from pydantic import Field, model_validator
from typing import Literal
from app.services.travel_lifecycle import Strict, database, find, public, audit
from app.services.billing_defaults import TaxSettings, resolve_invoice, BillingSettings, business_brand
from app.services.hotel_invoice_numbering import HotelNumbering, next_number, validate_setup
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.invoices import cleared
from app.services.document_templates import prepare_document_data, compile_document


class Settings(Strict):
    logoMode: Literal["business", "custom", "none"] = "business"
    logoData: str = Field(default="", max_length=100_000)
    revision: int = Field(default=0, ge=0)
    name: str = Field(min_length=1, max_length=180)
    address: str = Field(min_length=1, max_length=1500)
    city: str = Field(min_length=1, max_length=180)
    email: str = Field(default='', max_length=250)
    phone: str = Field(default='', max_length=60)
    gstin: str = Field(default='', max_length=30)
    template_id: str = 'default:invoice-general:light:v2'
    tax: TaxSettings
    numbering: HotelNumbering


    @model_validator(mode='after')
    def validate_logo(self):
        BillingSettings(logoMode=self.logoMode, logoData=self.logoData)
        return self


async def settings(name):
    db = database(name)
    row = await db['document_settings'].find_one({'_id': 'travel_billing'})
    if not row: return None
    row = deepcopy(row)
    for kind in ('gst', 'regular'):
        counter = await db['travel_invoice_counters'].find_one({'_id': f"{row['numbering']['fiscalYear']}:{kind}"})
        if counter: row['numbering'][kind]['lastIssued'] = max(row['numbering'][kind]['lastIssued'], counter.get('value', 0))
    return public(row)


async def save_settings(name, payload, actor):
    db = database(name)
    async with inventory_lock(name, 'travel'):
        existing = await settings(name)
        if (existing or {}).get('revision', 0) != payload.revision: raise HTTPException(409, 'Invoice settings changed. Reload before saving.')
        if payload.tax.enabled and not payload.gstin: raise HTTPException(422, 'Enter the business GSTIN before enabling GST.')
        await resolve_invoice(db, payload.template_id, 'general')
        await validate_setup(db, payload.numbering, 'travel')
        doc = payload.model_dump() | {'revision': payload.revision + 1, 'updatedBy': actor, 'updatedAt': datetime.now(UTC).isoformat()}
        await db['document_settings'].update_one({'_id': 'travel_billing'}, {'$set': doc}, upsert=True)
        await audit(db, 'invoice.settings.saved', 'travel_billing', actor)
        return await settings(name)


async def snapshot(name, booking_id, gst_override=None, *, quote_preview=False):
    db = database(name)
    booking = await find(db, 'travel_bookings', booking_id)
    allowed = {'draft', 'quoted', 'confirmed'} if quote_preview else {'confirmed', 'in_progress', 'completed'}
    if booking['status'] not in allowed: raise HTTPException(422, 'Select an active draft/quoted booking for a customer quote.' if quote_preview else 'Confirm the booking before invoicing.')
    config = await settings(name)
    if not config: raise HTTPException(422, 'Save Travel Invoice Settings with an explicit tax choice and number series first.')
    if booking['total_amount_minor'] <= 0: raise HTTPException(422, 'Invoice requires a positive reviewed booking amount.')
    tax = deepcopy(config['tax'])
    if gst_override is not None: tax['enabled'] = gst_override
    if tax['enabled'] and not config['gstin'].strip(): raise HTTPException(422, 'Enter the Travel business GSTIN before creating a GST invoice.')
    if tax['enabled'] and not any(tax[key] > 0 for key in ('cgst_rate','sgst_rate','igst_rate')): raise HTTPException(422, 'Configure Travel GST rates before creating a GST invoice.')
    brand = await business_brand(db)
    from app.services.brand_assets import invoice_logo
    logo = (await invoice_logo(db,brand,config))['image']
    source = await resolve_invoice(db, config['template_id'], 'general')
    data = cleared(deepcopy(source['data']))
    data['theme'] = deepcopy(source['data'].get('theme', {}))
    data['business'].update(name=config['name'], address_line1=config['address'], city=config['city'], email=config['email'], phone=config['phone'], gstin=config['gstin'], logo_url=logo)
    data['currency'] = {'code': booking['currency'], 'symbol': booking['currency'] + ' ', 'grouping': 'indian' if booking['currency'] == 'INR' else 'western'}
    invoice = data['invoice']
    invoice.update(billing_kind='general', number='DRAFT', date=datetime.now(UTC).date().isoformat(), badge_text='DRAFT GST INVOICE' if tax['enabled'] else 'DRAFT INVOICE', place_of_supply=config['city'], po_reference=booking_id, due_date='', show_bank_details=False, tax=tax, tax_source='invoice' if gst_override is not None else 'business')
    customer = booking['customer_snapshot']
    invoice['client'].update(name=customer['name'], address_line1=customer.get('address', ''), email=customer.get('email', ''), phone=customer.get('phone', ''))
    breakdown = f"Base amount {booking['currency']} {booking['base_amount_minor'] / 100:.2f}"
    breakdown += ''.join(f"; {a['label']}: {a['amount_minor'] / 100:+.2f}" for a in booking['adjustments'])
    # Shared invoice arithmetic accepts positive charges. Represent the reviewed
    # net trip as one charge and retain every manual adjustment in its breakdown.
    invoice['items'] = [{'name': booking['title'], 'description': f"{len(booking['travelers'])} travelers; {booking['departure_date']} to {booking['return_date']}. {breakdown}", 'qty': 1, 'rate': booking['total_amount_minor'] / 100}]
    invoice['terms'] = ['Net trip charge includes the manually selected adjustments shown above.', 'Issued invoice is not proof of payment. Payment reconciliation is separate.']
    data = prepare_document_data(data)
    agreement = None
    if not quote_preview:
        from app.services.travel_customer_quotes import invoice_agreement
        agreement = await invoice_agreement(db, booking, data)
        if agreement:
            data['invoice']['terms'].append(agreement['terms'])
    fingerprint = sha256(json.dumps({'booking': public(booking), 'gstOverride':gst_override, 'logo':logo, 'settings': {k:v for k,v in config.items() if k != 'numbering'}, 'numbering': {k:v for k,v in config['numbering'].items() if k == 'fiscalYear'}, 'template': source['html']}, sort_keys=True, default=str).encode()).hexdigest()
    if agreement:
        fingerprint = sha256(json.dumps({'source': fingerprint, 'agreement': agreement}, sort_keys=True).encode()).hexdigest()
    try: html = compile_document(source['html'], data)
    except Exception: raise HTTPException(422, 'Travel invoice template could not compile. Review Invoice Settings.') from None
    result = {'_id': booking_id, 'bookingId': booking_id, 'status': 'draft', 'gstOverride':gst_override, 'sourceHash': fingerprint, 'data': data, 'templateHtml': source['html'], 'html': html, 'paymentStatus': 'unreconciled'}
    if agreement:
        result['customerAgreement'] = agreement
    if quote_preview:
        result['quoteBooking'] = booking
    return result


async def read(name, booking_id):
    await find(database(name), 'travel_bookings', booking_id)
    return await database(name)['travel_invoices'].find_one({'_id': booking_id})


async def draft(name, booking_id, actor, refresh=False, gst_override=None, override_supplied=False):
    async with inventory_lock(name, 'travel'):
        existing = await read(name, booking_id)
        if existing and (existing['status'] == 'issued' or not refresh): return existing
        doc = await snapshot(name, booking_id, gst_override if override_supplied else (existing or {}).get('gstOverride'))
        doc.update(updatedAt=datetime.now(UTC).isoformat(), updatedBy=actor)
        await database(name)['travel_invoices'].update_one({'_id': booking_id}, {'$set': doc}, upsert=True)
        await audit(database(name), 'invoice.draft', booking_id, actor)
        return doc


async def finalize(name, booking_id, source_hash, actor):
    async with inventory_lock(name, 'travel'):
        db = database(name)
        existing = await read(name, booking_id)
        if not existing: raise HTTPException(409, 'Create and review a draft first.')
        if existing['status'] == 'issued': return existing
        latest = await snapshot(name, booking_id, existing.get('gstOverride'))
        if source_hash != existing['sourceHash'] or source_hash != latest['sourceHash']: raise HTTPException(409, 'Booking or settings changed. Refresh and review the draft.')
        config = await settings(name)
        number = await next_number(db, config['numbering'], 'gst' if existing['data']['invoice']['tax']['enabled'] else 'regular', booking_id, 'travel')
        data = deepcopy(existing['data'])
        data['invoice'].update(number=number, badge_text='GST INVOICE' if existing['data']['invoice']['tax']['enabled'] else 'INVOICE', date=datetime.now(UTC).date().isoformat())
        issued = existing | {'status': 'issued', 'number': number, 'data': data, 'html': compile_document(existing['templateHtml'], data), 'issuedAt': datetime.now(UTC).isoformat(), 'issuedBy': actor}
        await db['travel_invoices'].update_one({'_id': booking_id, 'status': 'draft'}, {'$set': issued})
        await audit(db, 'invoice.issued', booking_id, actor)
        return issued
