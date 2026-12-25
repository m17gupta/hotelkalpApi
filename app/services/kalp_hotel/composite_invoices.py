"""Independent manual and consolidated group invoices use the Hotel compiler/series."""
from copy import deepcopy
from datetime import datetime, UTC
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid5, NAMESPACE_URL
from app.db.hotel_scope import property_identity
from fastapi import HTTPException
from app.schemas.kalp_hotel.reservation_groups import ManualInvoiceInput
from app.repositories.kalp_hotel import bookings, hotel_settings
from app.services.kalp_hotel.invoices import database, cleared
from app.services.kalp_hotel.reservation_groups import fingerprint
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.billing_defaults import read_settings, resolve_invoice, apply_billing_defaults, resolved_billing_profile
from app.services.document_templates import prepare_document_data, compile_document
from app.services.hotel_invoice_numbering import next_number
from app.services.kalp_hotel.transaction_support import require_transactions


def public(doc):
    return {key:value for key,value in doc.items() if key not in {'_id','templateHtml'}} if doc else None


async def check_claims(db,booking_ids,invoice_id):
    # A Travel-linked group is fulfilled here, but its customer agreement and
    # trip charge live in Travel. Do not independently bill those room charges.
    # Supplier settlement and split billing need an explicit reviewed workflow.
    if booking_ids:
        linked = await db['hotel_reservation_groups'].find_one({
            'bookingIds': {'$in': list(booking_ids)},
            '$or': [{'travelBookingId': {'$exists': True, '$nin': [None, '']}},
                    {'travelAllocationPlanId': {'$exists': True, '$nin': [None, '']}}]})
        if linked:
            raise HTTPException(409, 'These rooms belong to a Travel booking. Review billing in Travel before issuing separate Hotel room charges; supplier or split billing requires a reviewed workflow.')
    for booking_id in booking_ids:
        claim=await db['hotel_invoice_claims'].find_one({'_id':booking_id})
        if claim and claim['invoiceId']!=invoice_id:raise HTTPException(409,'A selected booking is already billed by another invoice. Consolidation would duplicate charges.')
        issued=await db['hotel_invoices'].find_one({'_id':booking_id,'status':'issued'})
        if issued and booking_id!=invoice_id:raise HTTPException(409,'A selected booking already has an issued invoice. Exclude it; issued charges cannot be billed again.')


async def compiled_snapshot(db_name,identity,source_type,payer,currency,reference,lines,notes,gst_enabled,source_evidence,booking_ids=None,group_identity=None,billing_kind='hotel'):
    db=database(db_name);profile=await resolved_billing_profile(db,billing_kind);settings=profile['settings'];hotel=await hotel_settings.get_first(db_name)
    # Food is a shared module: its issuer is the central business profile.
    # The legacy Hotel profile remains a compatibility fallback, never a new record.
    if billing_kind == 'food':
        brand = profile['brand']; contact = brand['contact']
        address = ', '.join(filter(None, [contact['addressLine1'] or contact['address'], contact['addressLine2'], contact['state'], contact['postalCode']]))
        if brand['name'] and address:
            class BusinessIssuer(SimpleNamespace):
                def model_dump(self, **kwargs): return vars(self)
            hotel = BusinessIssuer(name=brand['name'], legal_name=brand['name'], address=address,
                                   city=contact['city'], email=contact['email'], phone=contact['phone'], contact_number='', website='')
    if not hotel or not hotel.name.strip() or not hotel.address.strip():raise HTTPException(422,'Complete the business name and address in Business profile before invoicing.')
    if gst_enabled is None and not profile['taxConfirmed']:raise HTTPException(422,'Save the applicable '+billing_kind+' tax choice in Invoice Settings.')
    tax=deepcopy(profile['tax'])
    if gst_enabled is not None:tax['enabled']=gst_enabled
    is_gst=tax.get('scheme','gst')=='gst'
    if tax['enabled'] and is_gst and profile['registrationCountry'] not in ('','IN'):raise HTTPException(422,'Configure labelled taxes for the registered business country.')
    if tax['enabled'] and is_gst and (not settings['gstin'].strip() or not hotel.city.strip() or not any(tax[k]>0 for k in ('cgst_rate','sgst_rate','igst_rate'))):raise HTTPException(422,'GST requires saved GSTIN, city/place of supply and positive configured tax rates.')
    if len(currency)!=3 or not currency.isalpha() or currency!=currency.upper():raise HTTPException(422,'Use one three-letter invoice currency.')
    source=await resolve_invoice(db,settings['templates'][billing_kind],billing_kind)
    data=cleared(deepcopy(source['data']));data['theme']=deepcopy(source['data'].get('theme',{}))
    data['business'].update(name=hotel.legal_name.strip() or hotel.name,tagline=hotel.address,address_line1=hotel.address,city=hotel.city,email=hotel.email,phone=hotel.phone or hotel.contact_number,website=hotel.website,logo_alt=hotel.name)
    data['currency']={'code':currency,'symbol':currency+' ','grouping':'indian' if currency=='INR' else 'western'}
    invoice=data['invoice'];invoice.update(billing_kind=billing_kind,number='DRAFT',date=datetime.now(UTC).date().isoformat(),badge_text=source_type.upper()+' DRAFT',place_of_supply=hotel.city,po_reference=reference,due_date='',show_bank_details=False)
    invoice['client'].update(name=payer['name'],address_line1=payer.get('address',''),email=payer.get('email',''),phone=payer.get('phone',''),gstin=payer.get('gstin',''))
    invoice['client'].update(country=payer.get('country',''),tax_id=payer.get('tax_id',payer.get('gstin','')),tax_label='GSTIN' if payer.get('country')=='IN' else 'Tax ID')
    if source_evidence.get('stay'): invoice['stay']=source_evidence['stay']
    if source_evidence.get('dining'): invoice['dining']=source_evidence['dining']
    if payer.get('billingRecipient'):
        import json
        invoice['billing_recipient']=json.loads(json.dumps(payer['billingRecipient'],default=str))
    invoice['items']=lines;invoice['terms']=[notes] if notes else []
    invoice.pop('discount',None)
    if source_evidence.get('discount'):
        discount=source_evidence['discount']
        invoice['discount']={'amount':discount['amountMinor']/100,'label':discount.get('code') or 'Manual discount','reason':discount.get('reason','')}
        invoice['terms'].append('Discount: '+invoice['discount']['label']+' · '+invoice['discount']['reason'])
    invoice['terms']+=['Issued invoice is not proof of payment. Payment reconciliation is separate.']
    data=await apply_billing_defaults(db,data);data['invoice']['tax']=tax;data['invoice']['tax_source']='invoice' if gst_enabled is not None else 'business'
    for key,fallback in {'address_line1':hotel.address,'city':hotel.city,'email':hotel.email,'phone':hotel.phone or hotel.contact_number}.items():
        if not data['business'].get(key):data['business'][key]=fallback or ''
    data['business']['name']=data['business'].get('name') or hotel.legal_name.strip() or hotel.name
    data['business']['logo_alt']=data['business']['name']
    if Decimal(str(sum(Decimal(str(row['qty']))*Decimal(str(row['rate'])) for row in lines)))<=0:raise HTTPException(422,'Invoice charges must have a positive total.')
    data=prepare_document_data(data)
    if data['business'].get('logo_url') and not data['business']['logo_url'].startswith('data:'):data['business']['logo_url']=''
    template=source['html'].replace('<th>Nights</th>','<th>Units</th>').replace('Rate / night','Unit price').replace("'Rooms' if invoice.billing_kind == 'hotel' else 'Qty'","'Qty'")
    if source_type=='group':template=template.replace('>Guest:</span>','>Rooming:</span>').replace('>Check in / out:</span>','>Group dates:</span>')
    if source_type=='order' and billing_kind=='food':template=template.replace('>Table / Service:</span>','>Room / Service:</span>')
    try:html=compile_document(template,data)
    except Exception:raise HTTPException(422,'Configured Hotel invoice template could not compile. Review Invoice Settings.') from None
    source_hash=fingerprint({'source':source_evidence,'settings':settings,'brand':profile['brand'],'billingKind':billing_kind,'hotel':hotel.model_dump(mode='json',exclude={'created_at','updated_at'}),'payer':payer,'gst':gst_enabled})
    return {'_id':identity,'id':identity,'sourceType':source_type,'groupId':group_identity,'bookingIds':booking_ids or [],'status':'draft','sourceHash':source_hash,'gstOverride':gst_enabled,'data':data,'html':html,'templateHtml':template,'templateId':settings['templates'][billing_kind],'paymentStatus':'unreconciled','reference':reference,'currency':currency}


async def manual_snapshot(db_name,payload):
    if payload.billing_kind == 'food':
        from app.services.kalp_hotel.business_features import require_enabled
        await require_enabled(db_name, 'kitchen')
    if not payload.independent_charges:raise HTTPException(422,'Confirm these are independent charges, not booking charges already invoiced.')
    from app.services.kalp_hotel.business_compatibility import command_identity
    identity=await command_identity(database(db_name),'hotel_invoices',lambda scope:'manual-'+str(uuid5(NAMESPACE_URL,f'{scope}:{payload.request_key}')))
    lines=[{'name':row.description,'description':row.details,'qty':float(row.quantity),'nights':1,'rate':float(row.unit_price),'room':'','date_range':'','occupancy':'','hsn':''} for row in payload.lines]
    evidence=payload.model_dump(mode='json',exclude={'revision', 'expected_source_hash'})
    return (await compiled_snapshot(db_name,identity,'manual',payload.payer.model_dump(),payload.currency,payload.reference,lines,payload.notes,payload.gst_enabled,evidence,billing_kind=payload.billing_kind)) | {'billingKind': payload.billing_kind, 'revision': 0}


async def group_snapshot(db_name,group_identity,gst_enabled=None):
    db=database(db_name);group=await db['hotel_reservation_groups'].find_one({'_id':group_identity})
    if not group:raise HTTPException(404,'Reservation group not found.')
    identity='group-'+group_identity;lines=[];active=[];evidence=[];currencies=set()
    await check_claims(db,group['bookingIds'],identity)
    for booking_id in group['bookingIds']:
        booking=await bookings.get_by_id(db_name,booking_id)
        if not booking or booking.group_id!=group_identity:raise HTTPException(409,'Group booking references require reconciliation.')
        if booking.is_test or getattr(booking,'sample_data',False):raise HTTPException(422,'Sample stays cannot be consolidated into an operational invoice.')
        if booking.status in {'cancelled','canceled','rejected','no-show'}:continue
        if not booking.base_quote:raise HTTPException(422,'Each group allocation needs a reviewed room quote.')
        room,meal,total=[Decimal(str(v)) for v in (booking.total_room_cost,booking.total_meal_cost,booking.grand_total)]
        if room<0 or meal<0 or room+meal!=total:raise HTTPException(422,'Reconcile each room and meal charge before consolidated invoicing.')
        currencies.add(booking.currency);active.append(booking_id)
        meal_quantity=(booking.base_quote or {}).get('mealQuantity', booking.meal_quantity)
        evidence.append(booking.model_dump(mode='json',exclude={'created_at','updated_at','check_in_actual','check_out_actual'}))
        for label,amount in [('Room charge',room),('Meal charge',meal)]:
            if amount>0:lines.append({'sourceBookingId':booking_id,'sourceBookingReference':booking.booking_ref or booking_id,'name':f'{label} · {booking.room_type_name}','description':f'{booking.guest_name or "Registration pending"}; {booking.nights} nights; {booking.check_in} to {booking.check_out}','qty':1,'nights':1,'rate':float(amount),'room':'','date_range':f'{booking.check_in} - {booking.check_out}','occupancy':str(booking.adults+booking.children),'mealQuantity':meal_quantity if label=='Meal charge' else None,'pricingEvidence':booking.base_quote})
    if len(currencies)!=1 or not active:raise HTTPException(422,'Consolidation requires active, charged bookings in one currency.')
    from app.services.kalp_hotel.source_advances import recipient_payer
    payer=recipient_payer(group['payer'],group.get('billingRecipient'))
    stay={'guest_name':'See room allocations','check_in':min(row['check_in'] for row in evidence),'check_out':max(row['check_out'] for row in evidence),
          'guests':sum(row['adults']+row['children'] for row in evidence),'plan':'Per room','registration_number':group['reference']}
    return await compiled_snapshot(db_name,identity,'group',payer,next(iter(currencies)),group['reference'],lines,'Consolidated room allocations. Each listed stay is billed once.',gst_enabled,{'groupRevision':group['revision'],'bookings':evidence,'stay':stay},active,group_identity)


async def save_draft(db_name,doc,actor,expected_revision,manual_input=None):
    db=database(db_name);existing=await db['hotel_invoices'].find_one({'_id':doc['_id']})
    signature=fingerprint(manual_input.model_dump(mode='json')) if manual_input else doc['sourceHash']
    if existing and existing.get('lastRequestHash')==signature:return public(existing)
    if existing and existing['status']=='issued':raise HTTPException(409,'Issued invoices are immutable. A correction workflow is required.')
    if expected_revision!=(existing or {}).get('revision',0):raise HTTPException(409,'Invoice draft changed. Reload before saving.')
    if existing and manual_input and existing['reference']!=manual_input.reference:raise HTTPException(409,'Keep the existing manual invoice reference when editing its draft.')
    await require_transactions(db)
    now=datetime.now(UTC);doc|={'revision':expected_revision+1,'updatedAt':now,'updatedBy':actor,'lastRequestHash':signature}
    if manual_input:doc['input']=manual_input.model_dump(mode='json')
    try:
        async with await db.client.start_session() as session:
            async with session.start_transaction():
                current=await db['hotel_invoices'].find_one({'_id':doc['_id']},session=session)
                if (current or {}).get('revision',0)!=expected_revision:raise HTTPException(409,'Invoice changed before save.')
                if manual_input:
                    ref=manual_input.reference.strip().casefold()
                    claim=await db['hotel_manual_invoice_references'].find_one({'_id':ref},session=session)
                    if claim and claim['invoiceId']!=doc['_id']:raise HTTPException(409,'This manual reference already has an invoice. Open it instead of duplicating charges.')
                    await db['hotel_manual_invoice_references'].update_one({'_id':ref},{'$set':{'invoiceId':doc['_id']}},upsert=True,session=session)
                await db['hotel_invoices'].replace_one({'_id':doc['_id']},doc,upsert=True,session=session)
                await db['audit_events'].insert_one({'action':'hotel.invoice.draft','invoiceId':doc['_id'],'sourceType':doc['sourceType'],'actorId':actor,'at':now},session=session)
    except HTTPException:raise
    except Exception as error:raise HTTPException(503,'Atomic invoice draft save could not be confirmed. Reload the invoice before retrying; Mongo transactions are required.') from error
    return public(doc)


async def manual_draft(db_name,payload,actor):
    await require_transactions(database(db_name))
    async with inventory_lock(db_name):
        doc = await manual_snapshot(db_name,payload)
        if payload.expected_source_hash is not None and payload.expected_source_hash != doc['sourceHash']:
            raise HTTPException(409, 'Invoice charges or settings changed. Preview the document again before saving.')
        return await save_draft(db_name,doc,actor,payload.revision,payload)


async def group_draft(db_name,group_identity,actor,gst_enabled=None,revision=0):
    await require_transactions(database(db_name))
    async with inventory_lock(db_name):return await save_draft(db_name,await group_snapshot(db_name,group_identity,gst_enabled),actor,revision)


async def read(db_name,identity):
    doc=await database(db_name)['hotel_invoices'].find_one({'_id':identity,'sourceType':{'$in':['manual','group','order','bookings']}})
    if not doc:raise HTTPException(404,'Invoice not found in this hotel.')
    return doc


async def issue(db_name,identity,source_hash,actor):
    db=database(db_name)
    existing=await read(db_name,identity)
    if existing['status']=='issued':return public(existing)
    await require_transactions(db)
    async with inventory_lock(db_name):
        existing=await read(db_name,identity)
        if existing['status']=='issued':return public(existing)
        if existing.get('documentType')=='proforma': raise HTTPException(409,'A proforma cannot be issued as a final invoice. Create a separate reviewed invoice.')
        if existing.get('selection'):
            from app.services.kalp_hotel.invoice_selection import Selection, snapshot
            latest=await snapshot(db_name,Selection.model_validate(existing['selection']))
        elif existing['sourceType']=='manual':latest=await manual_snapshot(db_name,ManualInvoiceInput.model_validate(existing['input']))
        elif existing['sourceType']=='group':latest=await group_snapshot(db_name,existing['groupId'],existing.get('gstOverride'))
        else:
            from app.services.kalp_hotel.source_advances import order_snapshot
            latest=await order_snapshot(db_name,existing['orderId'],existing['orderKind'])
        if source_hash!=existing['sourceHash'] or latest['sourceHash']!=source_hash:raise HTTPException(409,'Source charges or Hotel settings changed. Refresh and review the draft again.')
        await check_claims(db,existing['bookingIds'],identity)
        # Check fresh stay and order liabilities before claiming a final number.
        if existing.get('selection'):
            from app.services.kalp_hotel.payment_policy import require_paid
            for bid in existing['bookingIds']: await require_paid(db_name,bid)
        # Validate full collection before reserving any final invoice number.
        from app.services.kalp_hotel.source_advances import allocations
        receipts=await allocations(db_name,existing|{'number':''})
        settings=await read_settings(db);year=str(datetime.now(UTC).year)
        legacy=await db['hotel_invoice_counters'].find_one({'_id':year}) or {}
        setup=settings.get('hotelNumbering') or {'fiscalYear':year,'gst':{'prefix':'HT-GST','lastIssued':0},'regular':{'prefix':'HT','lastIssued':legacy.get('value',0)}}
        is_gst=existing['data']['invoice']['tax']['enabled'] and existing['data']['invoice']['tax'].get('scheme','gst')=='gst'
        number=await next_number(db,setup,'gst' if is_gst else 'regular',identity)
        data=deepcopy(existing['data']);data['invoice'].update(number=number,date=datetime.now(UTC).date().isoformat(),badge_text='GST INVOICE' if is_gst else 'INVOICE')
        if receipts:
            data['invoice']['payment']={'view':'snapshot','asOf':datetime.now(UTC).isoformat(),'status':'paid','currency':data['currency']['code'],'totalMinor':sum(r['amountMinor'] for r in receipts),'paidMinor':sum(r['amountMinor'] for r in receipts),'balanceMinor':0,'basis':'Confirmed receipts allocated at issuance; later settlement changes do not rewrite this document.'}
        issued=existing|{'status':'issued','number':number,'data':data,'html':compile_document(existing['templateHtml'],data),'issuedAt':datetime.now(UTC).isoformat(),'issuedBy':actor}
        for receipt in receipts: receipt['invoiceNumber']=number
        try:
            async with await db.client.start_session() as session:
                async with session.start_transaction():
                    if receipts:await db['hotel_finance_events'].insert_many(receipts,session=session)
                    for booking_id in existing['bookingIds']:
                        claim=await db['hotel_invoice_claims'].find_one({'_id':booking_id},session=session)
                        if claim and claim['invoiceId']!=identity:raise HTTPException(409,'A booking was billed by another invoice.')
                        await db['hotel_invoice_claims'].update_one({'_id':booking_id},{'$set':{'invoiceId':identity,'number':number}},upsert=True,session=session)
                    result=await db['hotel_invoices'].replace_one({'_id':identity,'status':'draft','sourceHash':source_hash},issued,session=session)
                    if not result.matched_count:raise HTTPException(409,'Invoice changed before issue. Reload it.')
                    await db['audit_events'].insert_one({'action':'hotel.invoice.issued','invoiceId':identity,'sourceType':existing['sourceType'],'number':number,'actorId':actor,'at':datetime.now(UTC)},session=session)
        except HTTPException:raise
        except Exception as error:raise HTTPException(503,'Invoice issue could not be confirmed. Reload before retrying. Reserved sequence numbers are never reused.') from error
        return public(issued)
