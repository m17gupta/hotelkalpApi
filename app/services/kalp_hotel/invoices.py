"""Immutable Hotel invoice snapshots built with the shared document compiler."""
from copy import deepcopy
from datetime import datetime, UTC
from decimal import Decimal
from hashlib import sha256
import json
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database
from app.repositories.kalp_hotel import bookings, customers, hotel_settings
from app.services.billing_defaults import read_settings, resolve_invoice, apply_billing_defaults, resolved_billing_profile
from app.services.document_templates import prepare_document_data, compile_document
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.transaction_support import require_transactions
from pymongo.errors import PyMongoError


def database(name):
    return get_runtime_motor_database(get_settings(), database_name=name)


def cleared(value):
    if isinstance(value, dict): return {key: cleared(item) for key, item in value.items()}
    if isinstance(value, list): return []
    if isinstance(value, bool): return False
    if isinstance(value, (int, float)): return 0
    return ""


async def snapshot(db_name, booking_id, gst_override=None):
    db = database(db_name)
    booking = await bookings.get_by_id(db_name, booking_id)
    if not booking: raise HTTPException(404, "Booking not found.")
    if booking.is_enquiry: raise HTTPException(409,'Convert this enquiry to a booking before invoicing.')
    from app.services.kalp_hotel.composite_invoices import check_claims
    await check_claims(db,[str(booking.id)],str(booking.id))
    if booking.is_test: raise HTTPException(422, "Operational invoices cannot be issued for sample bookings.")
    billing_profile = await resolved_billing_profile(db, 'hotel')
    settings = billing_profile['settings']
    if gst_override is None and not billing_profile['taxConfirmed']: raise HTTPException(422, "Review and save the applicable Hotel tax choice in Invoice Settings before invoicing.")
    hotel = await hotel_settings.get_first(db_name)
    if not hotel or not hotel.name.strip() or not hotel.address.strip():
        raise HTTPException(422, "Complete the Hotel Profile business name and address before invoicing.")
    if not booking.guest_name.strip(): raise HTTPException(422, "Complete the booking guest identity before invoicing.")
    tax = deepcopy(billing_profile['tax'])
    if gst_override is not None: tax['enabled'] = gst_override
    is_gst = tax.get('scheme', 'gst') == 'gst'
    if tax['enabled'] and is_gst and billing_profile['registrationCountry'] not in ('', 'IN'):
        raise HTTPException(422, 'Configure labelled taxes for the registered business country.')
    if tax['enabled'] and is_gst and not any(tax[key] > 0 for key in ('cgst_rate', 'sgst_rate', 'igst_rate')):
        raise HTTPException(422, 'Configure the Hotel GST rates in Invoice Settings before creating a GST invoice.')
    if tax['enabled'] and is_gst and (not settings['gstin'].strip() or not hotel.city.strip()):
        raise HTTPException(422, "GST invoices require configured GSTIN and Hotel Profile city/place of supply.")
    room, meal, quoted, tax_amt = map(
        lambda value: Decimal(str(value or 0)),
        (booking.total_room_cost, booking.total_meal_cost, booking.grand_total, getattr(booking, 'tax_amount', 0)),
    )
    if not all(value.is_finite() and value >= 0 for value in (room, meal, quoted, tax_amt)) or room + meal <= 0:
        raise HTTPException(422, "This booking has no valid room or meal amount. Open the booking, review its price and save it before creating an invoice.")
    expected_quoted = room + meal if getattr(booking, 'prices_include_tax', False) else room + meal + tax_amt
    if quoted != room + meal and abs(quoted - expected_quoted) > Decimal('0.01'):
        raise HTTPException(422, "Reconcile booking quoted total with room and meal charges before invoicing. Unsupported extra charges cannot be inferred.")
    source = await resolve_invoice(db, settings['templates']['hotel'], 'hotel')
    data = cleared(deepcopy(source['data']))
    data['theme'] = deepcopy(source['data'].get('theme', {}))
    data['business'].update(name=hotel.name, tagline=hotel.address, address_line1=hotel.address, city=hotel.city, email=hotel.email, phone=hotel.phone or hotel.contact_number, website=hotel.website, logo_alt=hotel.name)
    currency = booking.currency or ''
    if len(currency) != 3 or not currency.isalpha(): raise HTTPException(422, "Configure a three-letter booking currency.")
    data['currency'] = {'code': currency.upper(), 'symbol': currency.upper() + ' ', 'grouping': 'indian' if currency.upper() == 'INR' else 'western'}
    invoice = data['invoice']
    invoice.update(billing_kind='hotel', number='DRAFT', date=datetime.now(UTC).date().isoformat(), badge_text='DRAFT GST INVOICE' if tax['enabled'] and is_gst else 'DRAFT INVOICE', place_of_supply=hotel.city, po_reference=booking.booking_ref or str(booking.id), due_date='', show_bank_details=False)
    guest = await customers.get_by_id(db_name, booking.customer_id) if booking.customer_id else None
    invoice['client'].update(name=booking.guest_name, address_line1=guest.address or '' if guest else '')
    from app.repositories.kalp_hotel.compatibility import identity_filter
    raw_booking = await db['bookings'].find_one(await identity_filter(db['bookings'], booking_id)) or {}
    recipient = raw_booking.get('billingRecipient') or {'kind': 'guest'}
    if recipient.get('kind') == 'company':
        company = recipient.get('companySnapshot')
        if not company or not company.get('country') or not company.get('name'): raise HTTPException(422, 'Review the saved company billing recipient.')
        invoice['client'].update(name=company['name'], address_line1=company['addressLine1'],
            address_line2=', '.join(filter(None, [company.get('addressLine2'), company.get('city'), company.get('region'), company.get('postalCode'), company['country']])),
            country=company['country'], tax_id=company.get('taxId', ''), tax_label='GSTIN' if company['country']=='IN' else 'Tax ID',
            gstin=company.get('taxId', '') if company['country']=='IN' else '', email=company.get('email', ''), phone=company.get('phone', ''))
    invoice['billing_recipient'] = json.loads(json.dumps(recipient, default=str))
    invoice['stay'] = {'guest_name': booking.guest_name, 'check_in': booking.check_in, 'check_out': booking.check_out, 'guests': booking.adults + booking.children, 'registration_number': booking.booking_ref or str(booking.id), 'plan': booking.meal_plan_code or ''}
    invoice['charge_basis'] = 'stay'
    invoice['pricing_evidence'] = booking.base_quote or {}
    invoice['stay']['meal_quantity'] = (booking.base_quote or {}).get('mealQuantity', booking.meal_quantity)
    invoice['stay']['meal_rate_unit'] = 'person-night'
    invoice['items'] = [{'name': label, 'description': f'{booking.nights} nights; recorded total for entire stay', 'date_range': f'{booking.check_in} – {booking.check_out}', 'room': '', 'occupancy': str(booking.adults + booking.children), 'nights': 1, 'qty': 1, 'rate': float(amount)} for label, amount in [('Room charges · entire stay', room), ('Meal charges · entire stay', meal)] if amount > 0]
    for item in invoice['items']:
        if item['name'].startswith('Meal') and invoice['stay']['meal_quantity'] is not None:
            item['description'] = f"{invoice['stay']['meal_quantity']} meal guests × {booking.nights} nights; recorded net total"
    invoice['terms'] = ['Issued invoice is not proof of payment. Payment reconciliation is separate.']
    data = await apply_billing_defaults(db, data)
    # Legacy Hotel profiles remain valid sources when the shared business profile
    # has not yet been completed. Never overwrite configured shared brand values.
    # The legacy v2 header prints the address through its tagline slot. Keep
    # that trusted Hotel-profile fallback after shared defaults clear samples.
    for key, fallback in {'address_line1': hotel.address, 'tagline': hotel.address, 'city': hotel.city, 'email': hotel.email, 'phone': hotel.phone or hotel.contact_number, 'website': hotel.website}.items():
        if not data['business'].get(key): data['business'][key] = fallback or ''
    data['invoice']['tax'] = tax
    data['invoice']['tax_source'] = 'invoice' if gst_override is not None else 'business'
    data = prepare_document_data(data)
    data['business']['name'] = data['business'].get('name') or hotel.legal_name.strip() or hotel.name
    data['business']['logo_alt'] = data['business']['name']
    # A snapshot may use an embedded configured logo; never print sample logos.
    if data['business'].get('logo_url') and not data['business']['logo_url'].startswith('data:'):
        data['business']['logo_url'] = ''
    fingerprint = sha256(json.dumps({'booking': booking.model_dump(mode='json',exclude={'created_at','updated_at'}), 'recipient': recipient, 'brand': billing_profile['brand'], 'settings': settings, 'gstOverride': gst_override, 'hotel': hotel.model_dump(mode='json',exclude={'created_at','updated_at'}), 'guest': guest.model_dump(mode='json',exclude={'created_at','updated_at'}) if guest else None}, sort_keys=True, default=str).encode()).hexdigest()
    # The booking stores stay totals, not a nightly rate schedule. Keep the
    # shared design, with truthful whole-stay column labels in this snapshot.
    template_html = source['html'].replace('<th>Nights</th>', '<th>Stays</th>').replace('Rate / night', 'Stay charge').replace("'Rooms' if invoice.billing_kind == 'hotel' else 'Qty'", "'Qty'")
    try: html = compile_document(template_html, data)
    except Exception: raise HTTPException(422, "Configured Hotel invoice template could not compile. Review Invoice Settings.") from None
    return {'_id': str(booking.id), 'bookingId': str(booking.id), 'status': 'draft', 'gstOverride': gst_override, 'sourceHash': fingerprint, 'data': data, 'templateHtml': template_html, 'templateId': settings['templates']['hotel'], 'html': html, 'paymentStatus': 'unreconciled'}


async def read(db_name, booking_id):
    booking = await bookings.get_by_id(db_name, booking_id)
    if not booking: raise HTTPException(404, "Booking not found.")
    return await database(db_name)['hotel_invoices'].find_one({'_id': str(booking.id)})


async def draft(db_name, booking_id, actor, refresh=False, gst_override=None, override_supplied=False):
    # A booking with advances needs atomic allocation when issued. Do not create
    # a new draft/audit for that dependent flow on an unsupported deployment.
    db = database(db_name)
    existing = await read(db_name, booking_id)
    if existing and (existing['status'] == 'issued' or not refresh): return existing
    if await db['hotel_booking_advances'].find_one({'_id': booking_id}):
        await require_transactions(db)
    async with inventory_lock(db_name):
        existing = await read(db_name, booking_id)
        if existing and (existing['status'] == 'issued' or not refresh): return existing
        choice = gst_override if override_supplied else (existing or {}).get('gstOverride')
        doc = await snapshot(db_name, booking_id, choice)
        doc.update(updatedAt=datetime.now(UTC).isoformat(), updatedBy=actor)
        await database(db_name)['hotel_invoices'].update_one({'_id': doc['_id']}, {'$set': {key:value for key,value in doc.items() if key not in {'_id','_property_id'}}}, upsert=True)
        await database(db_name)['audit_events'].insert_one({'action': 'hotel.invoice.draft', 'actorId': actor, 'bookingId': doc['_id'], 'at': datetime.now(UTC)})
        return doc


async def finalize(db_name, booking_id, source_hash, actor):
    db = database(db_name)
    previous = await read(db_name, booking_id)
    if previous and previous['status'] == 'issued': return previous
    if await db['hotel_booking_advances'].find_one({'_id': booking_id}):
        await require_transactions(db)
    async with inventory_lock(db_name):
        db = database(db_name)
        existing = await read(db_name, booking_id)
        if not existing: raise HTTPException(409, "Create and review a draft first.")
        if existing['status'] == 'issued': return existing
        latest = await snapshot(db_name, booking_id, existing.get('gstOverride'))
        if source_hash != existing['sourceHash'] or latest['sourceHash'] != source_hash:
            raise HTTPException(409, "Booking or invoice settings changed. Refresh and review the draft before finalizing.")
        from app.services.kalp_hotel.booking_advances import allocations
        receipts = await allocations(db_name, booking_id, existing | {'number': ''})
        if receipts: await require_transactions(db)
        settings = await read_settings(db)
        if settings.get('hotelNumbering'):
            from app.services.hotel_invoice_numbering import next_number
            number = await next_number(db, settings['hotelNumbering'], 'gst' if existing['data']['invoice']['tax']['enabled'] and existing['data']['invoice']['tax'].get('scheme', 'gst') == 'gst' else 'regular', existing['_id'])
        else:
            from app.services.hotel_invoice_numbering import next_number
            year = str(datetime.now(UTC).year)
            legacy = await db['hotel_invoice_counters'].find_one({'_id':year}) or {}
            setup = {'fiscalYear':year, 'gst':{'prefix':'HT-GST','lastIssued':0},
                     'regular':{'prefix':'HT','lastIssued':legacy.get('value',0)}}
            number = await next_number(db, setup, 'gst' if existing['data']['invoice']['tax']['enabled'] and existing['data']['invoice']['tax'].get('scheme', 'gst') == 'gst' else 'regular', existing['_id'])
        data = deepcopy(existing['data'])
        data['invoice'].update(number=number, badge_text='GST INVOICE' if existing['data']['invoice']['tax']['enabled'] and existing['data']['invoice']['tax'].get('scheme', 'gst') == 'gst' else 'INVOICE', date=datetime.now(UTC).date().isoformat())
        issued = existing | {'status': 'issued', 'number': number, 'data': data, 'html': compile_document(existing['templateHtml'], data), 'issuedAt': datetime.now(UTC).isoformat(), 'issuedBy': actor}
        for receipt in receipts: receipt['invoiceNumber'] = number
        changes = {'$set': {key:value for key,value in issued.items() if key not in {'_id','_property_id'}}}
        audit = {'action': 'hotel.invoice.issued', 'actorId': actor, 'bookingId': existing['_id'], 'number': number, 'at': datetime.now(UTC)}
        if receipts:
            # Issued snapshot and receipt allocation commit together. A retry reads
            # the issued snapshot above, so a receipt cannot be allocated twice.
            try:
                async with await db.client.start_session() as transaction:
                    async with transaction.start_transaction():
                        await db['hotel_finance_events'].insert_many(receipts, session=transaction)
                        result = await db['hotel_invoices'].update_one({'_id': existing['_id'], 'status': 'draft', 'sourceHash': source_hash}, changes, session=transaction)
                        if result.matched_count != 1: raise HTTPException(409, 'Invoice changed before issue. Reload it.')
                        await db['audit_events'].insert_one(audit, session=transaction)
            except PyMongoError as error:
                raise HTTPException(503, 'Invoice issue could not be confirmed. Reload before retrying. Reserved sequence numbers are never reused.') from error
        else:
            await db['hotel_invoices'].update_one({'_id': existing['_id'], 'status': 'draft'}, changes)
            await db['audit_events'].insert_one(audit)
        return issued
