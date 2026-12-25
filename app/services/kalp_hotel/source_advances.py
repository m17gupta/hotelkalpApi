"""Paid group and order invoices over the canonical compiler and settlement ledger.

Order lines are read from their saved prices, never entered as manual charges.
Group receipts reserve the same booking claims used by consolidated issuance.
"""
from datetime import datetime, UTC
from fastapi import HTTPException
from app.services.kalp_hotel.mobile_operations import database, booking, fingerprint, bill_to, company
from app.services.kalp_hotel.booking_advances import amount_minor
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.transaction_support import transaction_support, require_transactions
from pymongo.errors import PyMongoError, DuplicateKeyError
from app.services.kalp_hotel.charge_breakdown import breakdown


def invoice_id(kind, identity):
    if kind not in {'group', 'kitchen', 'service'}: raise HTTPException(404, 'Billing source not found.')
    return 'group-'+identity if kind == 'group' else 'order-'+kind+'-'+identity


def recipient_payer(payer, recipient):
    if not recipient or recipient.get('kind') != 'company': return dict(payer)
    chosen = recipient.get('companySnapshot') or {}
    if not chosen.get('name') or not chosen.get('country'): raise HTTPException(422, 'Review the saved company billing recipient.')
    return {'name': chosen['name'], 'address': ', '.join(filter(None, [chosen.get(k) for k in ('addressLine1','addressLine2','city','region','postalCode','country')])),
            'country': chosen['country'], 'tax_id': chosen.get('taxId',''), 'gstin': chosen.get('taxId','') if chosen['country']=='IN' else '',
            'email': chosen.get('email',''), 'phone': chosen.get('phone',''), 'billingRecipient': recipient}


async def source(name, kind, identity):
    invoice_id(kind, identity)
    row = await database(name)['hotel_reservation_groups' if kind=='group' else 'hotel_service_orders'].find_one({'_id': identity})
    if not row: raise HTTPException(404, 'Billing source not found in this business.')
    if row.get('isTest') or row.get('is_test') or row.get('sampleData') or row.get('sample_data'): raise HTTPException(422, 'Sample records cannot record funds.')
    return row


async def order_snapshot(name, identity, kind):
    from app.services.kalp_hotel.composite_invoices import compiled_snapshot
    row = await source(name, kind, identity)
    if row['status']=='cancelled': raise HTTPException(409, 'Cancelled orders cannot be billed.')
    selected = [line for line in row['lines'] if line['kind']==kind]
    if not selected: raise HTTPException(422, 'This order has no '+kind+' charges.')
    if row.get('bookingId'):
        stay = await booking(name, row['bookingId'])
        if stay.is_test or getattr(stay,'sample_data',False): raise HTTPException(422, 'Sample stays cannot create order invoices.')
        if kind == 'kitchen' and row.get('target') in {'table', 'dine_in'}:
            # A stay link exposes this separate bill at checkout; it is not a
            # request to inherit the stay's company billing recipient.
            payer = dict(row.get('customer') or {})
            payer['name'] = payer.get('name') or row.get('guest') or stay.guest_name
        else:
            recipient = await bill_to(name, row['bookingId'])
            payer = recipient_payer({'name': row.get('guest') or stay.guest_name, 'email': stay.guest_email, 'phone': stay.guest_phone}, recipient)
    elif kind == 'kitchen' and row.get('target') in {'table', 'dine_in', 'takeaway', 'delivery'}:
        payer = dict(row.get('customer') or {})
        payer['name'] = payer.get('name') or row.get('guest') or 'Walk-in customer'
    else:
        raise HTTPException(422, 'Review this order’s billing recipient and service target.')
    if not payer['name']: raise HTTPException(422, 'Complete the billing recipient before invoicing this order.')
    target = ' · '.join(filter(None, [row.get('areaName'), row.get('tableName')])) if row.get('target') == 'table' else row.get('target') if row.get('target') == 'dine_in' else 'Room '+str(row.get('room') or '') if row.get('bookingId') else row.get('target', '')
    lines = [{'name': line['name'], 'description': ' · '.join(filter(None, [line['unit'], target, row.get('guest')])),
              'qty': line['quantity'], 'nights': 1, 'rate': line['rateMinor']/100, 'hsn': line.get('taxCode',''), 'room': row.get('room', ''), 'date_range': '', 'occupancy': ''} for line in selected]
    doc = await compiled_snapshot(name, invoice_id(kind, identity), 'order', payer, row['currency'], row['reference']+'/'+kind,
        lines, 'Saved '+kind+' order charges only. Room and meal-plan charges are billed separately.', None,
        {'orderId': identity, 'kind': kind, 'lines': selected, 'bookingId': row.get('bookingId'), 'guest': row.get('guest', ''), 'room': row.get('room', ''),
         'target': row.get('target', 'room'), 'source': row.get('source', 'direct'), 'externalReference': row.get('externalReference', ''), 'discount': row.get('discount'),
         'dining': {'table': target, 'service': row.get('source', 'direct').title(), 'order_number': row['reference']}},
        billing_kind='food' if kind=='kitchen' else 'general')
    doc.update(orderId=identity, orderKind=kind, relatedBookingId=row.get('bookingId'))
    return doc


async def snapshot(name, kind, identity):
    if kind=='group':
        from app.services.kalp_hotel.composite_invoices import group_snapshot
        return await group_snapshot(name, identity)
    return await order_snapshot(name, identity, kind)


async def events(name, doc):
    db = database(name)
    record = await db['hotel_source_advances'].find_one({'_id': doc['_id']}) or {}
    combined = list(record.get('events', []))
    if doc['sourceType'] in {'group','bookings'}:
        for bid in doc.get('bookingIds', []):
            child = await db['hotel_booking_advances'].find_one({'_id': bid}) or {}
            combined.extend({**entry, 'bookingId': bid} for entry in child.get('events', []))
    if len(combined)>1000: raise HTTPException(409, 'Receipt history requires paginated reconciliation.')
    return record, combined


async def read(name, kind, identity):
    raw = await source(name, kind, identity)
    iid = invoice_id(kind, identity)
    issued = await database(name)['hotel_invoices'].find_one({'_id': iid, 'status': 'issued'})
    if issued:
        from app.services.kalp_hotel.finance_ledger import read as read_ledger
        ledger=await read_ledger(name,iid); summary=ledger['summary']
        return {**summary,'invoiceId':iid,'invoiceUrl':'/hotel/invoices/'+iid,'invoiceIssued':True,
                'chargeMinor':summary['payableMinor'],'receivedMinor':summary['netPaidMinor'],
                'status':'unrecorded' if not ledger['events'] else 'paid' if summary['status']=='settled' else summary['status'],
                'events':ledger['events'],'canRecord':False,'canIssue':False,'invoiceReady':True,
                'overpaidMinor':summary['refundDueMinor'],'notice':'' if ledger['events'] else 'No payment history is recorded for this issued invoice. Reconcile historical collections before checkout.',
                'basis':'Issued invoice less credits; confirmed receipts less refunds',
                'breakdown':breakdown(issued,summary['payableMinor']),
                'issuancePolicy':'Full payment is required for final billing and checkout.'}
    notice, ready = '', False
    doc = issued
    if not doc:
        try: doc = await snapshot(name, kind, identity); ready = True
        except HTTPException as exc:
            if exc.status_code not in {409,422}: raise
            notice = str(exc.detail)
    if doc:
        total = amount_minor(doc['data']['invoice']['totals']['total_payable'])
        currency, source_hash = doc['data']['currency']['code'], doc['sourceHash']
    else:
        total = amount_minor(raw['total']) if kind=='group' else sum(line['amountMinor'] for line in raw['lines'] if line['kind']==kind)
        if kind=='kitchen':total-=int((raw.get('discount') or {}).get('amountMinor',0))
        currency, source_hash = raw['currency'], ''
        doc = {'_id': iid, 'sourceType': 'group' if kind=='group' else 'order', 'bookingIds': raw.get('bookingIds',[])}
    record, receipts = await events(name, doc)
    if any(row['currency']!=currency for row in receipts): raise HTTPException(409, 'Receipt currency needs reconciliation.')
    paid = sum(row['amountMinor'] for row in receipts)
    if paid>total: notice = 'Recorded receipts exceed the current charges. Reconcile the excess before issuing.'
    support = await transaction_support(database(name))
    from app.services.kalp_hotel.receipt_collection import split
    return {**split(receipts),'invoiceId': iid, 'invoiceUrl': '/hotel/invoices/'+iid, 'invoiceIssued': bool(issued), 'sourceHash': source_hash,
        'currency': currency, 'chargeMinor': total, 'receivedMinor': paid, 'balanceMinor': max(0,total-paid), 'overpaidMinor': max(0,paid-total),
        'revision': record.get('revision',0), 'events': [{k:v for k,v in row.items() if k!='requestFingerprint'} for row in receipts],
        'status': 'paid' if total>0 and paid>=total else 'partially_paid' if paid else 'unpaid', 'notice': notice,
        'canRecord': (kind!='group' or support['supported']) and ready and paid<total, 'canIssue': support['supported'] and ready and total>0 and paid==total, 'invoiceReady': ready,
        'receiptStorage':'transaction' if kind=='group' else 'single_document',
        'transactionSupport': support, 'breakdown': breakdown(doc,total),
        'issuancePolicy': 'Full payment of this current invoice quote is required before new issuance.',
        'basis': ('Consolidated room/meal quote including configured taxes' if kind=='group' else kind.title()+' order quote including configured taxes') if ready or issued else 'Stored charges only; invoice tax settings need review'}


async def record(name, kind, identity, payload, actor):
    signature = fingerprint(payload)
    db, iid = database(name), invoice_id(kind, identity)
    old = await db['hotel_source_advances'].find_one({'_id': iid}) or {}
    replay = next((row for row in old.get('events',[]) if row['requestKey']==payload['requestKey']), None)
    if replay:
        if replay['requestFingerprint']!=signature: raise HTTPException(409, 'Receipt key was used for different details.')
        return await read(name, kind, identity)
    if kind=='group':await require_transactions(db)
    async with inventory_lock(name):
        db, iid = database(name), invoice_id(kind, identity)
        old = await db['hotel_source_advances'].find_one({'_id': iid}) or {}
        replay = next((row for row in old.get('events',[]) if row['requestKey']==payload['requestKey']), None)
        if replay:
            if replay['requestFingerprint']!=signature: raise HTTPException(409, 'Receipt key was used for different details.')
            return await read(name, kind, identity)
        current = await read(name, kind, identity)
        if current.get('invoiceIssued'): raise HTTPException(409, 'Record further receipts against the issued invoice ledger.')
        if kind=='group' and not current['transactionSupport']['supported']:
            raise HTTPException(503, current['transactionSupport']['reason'])
        if not current['invoiceReady']: raise HTTPException(409, current['notice'] or 'Review invoice settings before payment.')
        if payload['sourceHash']!=current['sourceHash'] or payload['expectedRevision']!=current['revision']: raise HTTPException(409, 'Charges or receipts changed. Reload before recording.')
        if payload['currency']!=current['currency']: raise HTTPException(422, 'Receipt currency must match this invoice quote.')
        if payload['amountMinor']>current['balanceMinor']: raise HTTPException(409, 'Receipt exceeds the current outstanding amount.')
        if len(current['events'])>=1000: raise HTTPException(409, 'Receipt history requires reconciliation.')
        if payload['reference'].strip() and any(row['reference']==payload['reference'] and row['method']==payload['method'] for row in current['events']): raise HTTPException(409, 'This receipt reference is already recorded.')
        doc = await snapshot(name, kind, identity)
        from app.services.kalp_hotel.receipt_collection import validate, metadata
        await validate(db,payload,doc.get('bookingIds',[]) or [doc.get('relatedBookingId')])
        entry = {'id': fingerprint([iid,payload['requestKey']]), 'requestKey': payload['requestKey'], 'requestFingerprint': signature,
                 'amountMinor': payload['amountMinor'], 'currency': payload['currency'], 'method': payload['method'],
                 'reference': payload['reference'], 'note': payload['note'], 'actorId': actor, 'createdAt': datetime.now(UTC)}
        entry.update(metadata(payload))
        if kind!='group':
            # Order receipts have no shared room claims: the event, revision and
            # retry fingerprint commit together in a single atomic document.
            # Final issuance still uses the transaction-protected invoice path.
            if doc.get('bookingIds'):raise HTTPException(409,'Shared room receipts require group billing.')
            selector={'_id':iid,'revision':current['revision']} if current['revision'] else {'_id':iid,'$or':[{'revision':0},{'revision':{'$exists':False}}]}
            try:
                saved=await db['hotel_source_advances'].update_one(selector,{'$push':{'events':entry},'$inc':{'revision':1},'$set':{'updatedAt':datetime.now(UTC)},'$setOnInsert':{'sourceKind':kind,'sourceId':identity}},upsert=not old)
            except DuplicateKeyError:
                raise HTTPException(409,'Payment history changed. Reload before recording this receipt again.') from None
            if not saved.matched_count and saved.upserted_id is None:raise HTTPException(409,'Payment history changed. Reload before recording this receipt again.')
            return await read(name,kind,identity)
        try:
            async with await db.client.start_session() as transaction:
                async with transaction.start_transaction():
                    # Reserve the canonical booking claim with the receipt.
                    for bid in doc.get('bookingIds',[]):
                        claim = await db['hotel_invoice_claims'].find_one({'_id': bid}, session=transaction)
                        if claim and claim['invoiceId']!=iid: raise HTTPException(409, 'A room is assigned to another invoice.')
                        await db['hotel_invoice_claims'].update_one({'_id': bid}, {'$set': {'invoiceId': iid, 'paymentReserved': True}}, upsert=True, session=transaction)
                    await db['hotel_source_advances'].update_one({'_id': iid}, {'$push': {'events': entry}, '$inc': {'revision': 1},
                        '$set': {'updatedAt': datetime.now(UTC)}, '$setOnInsert': {'sourceKind': kind, 'sourceId': identity}}, upsert=True, session=transaction)
        except PyMongoError as error:
            raise HTTPException(503, 'Receipt save could not be confirmed. Refresh payment status before retrying the same receipt; no non-atomic fallback was attempted.') from error
        return await read(name, kind, identity)


async def allocations(name, invoice):
    if invoice['sourceType']=='manual': return []
    _, receipts = await events(name, invoice)
    currency = invoice['data']['currency']['code']
    total = amount_minor(invoice['data']['invoice']['totals']['total_payable'])
    if not receipts or any(row['currency']!=currency for row in receipts) or sum(row['amountMinor'] for row in receipts)!=total:
        raise HTTPException(409, 'Recorded receipts must fully match the current quote before invoice issuance.')
    from app.services.kalp_hotel.receipt_collection import metadata
    return [{**metadata(row),'_id': 'advance-'+row['id'], 'invoiceId': invoice['_id'], 'invoiceNumber': invoice['number'],
        'kind': 'receipt', 'amountMinor': row['amountMinor'], 'currency': currency, 'mode': 'recorded', 'method': row['method'],
        'reference': row['reference'], 'reason': row['note'], 'actorId': row['actorId'], 'createdAt': row['createdAt'],
        'requestFingerprint': row['requestFingerprint'], 'sourceHash': invoice['sourceHash'], 'advanceId': row['id'],
        **({'bookingAdvanceId': row['id'], 'bookingId': row['bookingId']} if row.get('bookingId') else {})} for row in receipts]


async def issue(name, kind, identity, source_hash, actor):
    from app.services.kalp_hotel import composite_invoices
    iid = invoice_id(kind, identity)
    existing = await database(name)['hotel_invoices'].find_one({'_id': iid, 'status': 'issued'})
    if existing: return composite_invoices.public(existing)
    await require_transactions(database(name))
    async with inventory_lock(name):
        current = await read(name, kind, identity)
        if current['invoiceIssued']: return composite_invoices.public(await composite_invoices.read(name, iid))
        if not current['canIssue'] or current['sourceHash']!=source_hash: raise HTTPException(409, 'Review current charges and complete payment before issuing.')
        doc = await snapshot(name, kind, identity)
        existing = await database(name)['hotel_invoices'].find_one({'_id': iid}) or {}
        await composite_invoices.save_draft(name, doc, actor, existing.get('revision',0))
    # Canonical issue reacquires the same lock and verifies the current source again.
    return await composite_invoices.issue(name, iid, source_hash, actor)


async def group_bill_to(name, identity):
    row = await source(name, 'group', identity)
    return row.get('billingRecipient') or {'kind': 'guest', 'revision': 0, 'name': row['payer']['name']}


async def save_group_bill_to(name, identity, payload, actor):
    async with inventory_lock(name):
        current = await group_bill_to(name, identity)
        if await database(name)['hotel_invoices'].find_one({'_id': invoice_id('group',identity), 'status': 'issued'}): raise HTTPException(409, 'Issued group billing history cannot be rewritten.')
        if current['revision']!=payload['revision']: raise HTTPException(409, 'Group billing recipient changed. Reload before saving.')
        chosen = await company(name, payload['companyId']) if payload['kind']=='company' and payload.get('companyId') else None
        if payload['kind']=='company' and (not chosen or not chosen['active']): raise HTTPException(422, 'Choose an active company.')
        value = {**payload, 'revision': payload['revision']+1, 'companySnapshot': chosen, 'updatedAt': datetime.now(UTC), 'updatedBy': actor}
        await database(name)['hotel_reservation_groups'].update_one({'_id': identity}, {'$set': {'billingRecipient': value}})
        return value


async def reminder(name, kind, identity):
    raw = await source(name, kind, identity)
    state = await read(name, kind, identity)
    if state['invoiceIssued']: raise HTTPException(409, 'Use the issued invoice balance for reminders.')
    if not state['invoiceReady']: raise HTTPException(409, 'Review the current tax-inclusive charges before preparing a reminder.')
    if kind=='group': payer = recipient_payer(raw['payer'], raw.get('billingRecipient'))
    else:
        # The canonical order invoice already resolves its own dining recipient
        # or explicit room-service bill-to. A linked stay is not payer authority.
        doc = await snapshot(name, kind, identity)
        if doc['sourceHash'] != state['sourceHash']:
            raise HTTPException(409, 'Order charges or recipient changed. Reload before preparing a reminder.')
        payer = doc['data']['invoice']['client']
    return {'email': payer.get('email',''), 'subject': 'Payment reminder · '+raw['reference'], 'sent': False,
            'text': f"Hello {payer['name']}, the outstanding amount for {raw['reference']} ({kind}) is {state['currency']} {state['balanceMinor']/100:.2f}. Please contact the hotel to arrange payment."}
