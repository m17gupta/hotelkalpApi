"""Recorded pre-invoice receipts, allocated once to the canonical invoice ledger.

This records operator-confirmed funds; it never charges a card or marks a gateway
transaction paid. Receipt evidence and issued invoice snapshots remain distinct.
"""
from datetime import datetime, UTC
from decimal import Decimal
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from app.services.kalp_hotel.charge_breakdown import breakdown
from app.services.kalp_hotel.mobile_operations import database, booking, fingerprint
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.transaction_support import transaction_support


def amount_minor(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount * 100 != (amount * 100).to_integral_value(): raise ValueError()
        return int(amount * 100)
    except Exception: raise HTTPException(409, 'Reconcile the stored charge amount before recording payment.') from None


async def read(name, identity, *, check_transaction_support: bool = True):
    from app.services.kalp_hotel import invoices
    stay = await booking(name, identity)
    if stay.is_enquiry: raise HTTPException(409,'Convert this enquiry to a booking before recording payment.')
    db = database(name)
    claim = await db['hotel_invoice_claims'].find_one({'_id':identity})
    invoice_id = (claim or {}).get('invoiceId',identity)
    issued = await db['hotel_invoices'].find_one({'_id': invoice_id, 'status': 'issued'})
    record = await db['hotel_booking_advances'].find_one({'_id': identity}) or {}
    events = record.get('events', [])
    if len(events) > 1000: raise HTTPException(409, 'Receipt history needs paginated reconciliation.')
    currency = stay.currency.upper()
    if any(row['currency'] != currency for row in events): raise HTTPException(409, 'Receipt currency differs from the booking. Reconciliation is required.')
    total = amount_minor(stay.grand_total)
    quote_hash = fingerprint(stay.model_dump(mode='json'))
    notice, ready, quote = '', False, None
    if not issued:
        try:
            draft=await db['hotel_invoices'].find_one({'_id':identity,'status':'draft'})
            quote = await invoices.snapshot(name, identity, (draft or {}).get('gstOverride'))
            total = amount_minor(quote['data']['invoice']['totals']['total_payable'])
            quote_hash, ready = quote['sourceHash'], True
        except HTTPException as exc:
            if exc.status_code not in {409, 422}: raise
            notice = str(exc.detail)
    else:
        total = amount_minor(issued['data']['invoice']['totals']['total_payable'])
        quote_hash = issued['sourceHash']
        from app.services.kalp_hotel.finance_ledger import read as read_ledger
        ledger = await read_ledger(name, invoice_id)
        summary = ledger['summary']
        return {**summary, 'bookingId': identity, 'invoiceId': invoice_id, 'invoiceUrl':'/hotel/invoices/'+invoice_id if issued.get('sourceType') else '/hotel/booking-invoices/'+identity, 'sharedInvoice':invoice_id!=identity, 'invoiceIssued': True,
                'chargeMinor': summary['payableMinor'], 'receivedMinor': summary['netPaidMinor'],
                'status': 'unrecorded' if not ledger['events'] else 'paid' if summary['status']=='settled' else summary['status'],
                'events': ledger['events'], 'canIssue': False, 'canRecord': False, 'invoiceReady': True,
                'overpaidMinor': summary['refundDueMinor'], 'notice': '' if ledger['events'] else 'No payment history is recorded for this issued invoice. Reconcile historical collections before checkout.',
                'basis': 'Issued invoice less credits; confirmed receipts less refunds',
                'breakdown': breakdown(issued, summary['payableMinor']),
                'issuancePolicy': 'Full payment is required for final billing and checkout.'}
    paid = sum(row['amountMinor'] for row in events)
    if paid > total:
        notice = 'Recorded receipts exceed the current charges. Reconcile the excess before issuing an invoice.'
    support = await transaction_support(db) if check_transaction_support else {'supported': False, 'status': 'skipped', 'reason': ''}
    from app.services.kalp_hotel.receipt_collection import split
    return {**split(events),'bookingId': identity, 'currency': currency, 'chargeMinor': total, 'receivedMinor': paid,
            'balanceMinor': max(0, total-paid), 'overpaidMinor': max(0, paid-total), 'revision': record.get('revision', 0),
            'sourceHash': quote_hash, 'status': 'paid' if paid >= total and total > 0 else 'partially_paid' if paid else 'unpaid',
            'canIssue': support['supported'] and ready and total > 0 and paid == total, 'invoiceIssued': bool(issued),
            'canRecord': not issued and paid < total and stay.status not in {'cancelled', 'checked_out'}, 'transactionSupport': support,
            'receiptStorage': 'single_document',
            'invoiceReady': ready, 'notice': notice, 'events': events, 'breakdown': breakdown(quote, total),
            'issuancePolicy': 'Full payment of the current quote is required for final billing and checkout.',
            'basis': 'Invoice quote including configured taxes' if ready or issued else 'Recorded booking charges; invoice settings need review'}


async def record(name, identity, payload, actor):
    signature = fingerprint(payload)
    db = database(name)
    # Preserve successful historical replays without attempting another write.
    old = await db['hotel_booking_advances'].find_one({'_id': identity}) or {}
    replay = next((row for row in old.get('events', []) if row['requestKey'] == payload['requestKey']), None)
    if replay:
        if replay['requestFingerprint'] != signature: raise HTTPException(409, 'Receipt key was used for different details.')
        return await read(name, identity)
    # Booking receipts are one atomic document. Invoice issuance still requires
    # transactions when allocating these receipts into the settlement ledger.
    async with inventory_lock(name):
        db = database(name)
        existing = await db['hotel_booking_advances'].find_one({'_id': identity}) or {}
        replay = next((row for row in existing.get('events', []) if row['requestKey'] == payload['requestKey']), None)
        if replay:
            if replay['requestFingerprint'] != signature: raise HTTPException(409, 'Receipt key was used for different details.')
            return await read(name, identity)
        claim = await db['hotel_invoice_claims'].find_one({'_id': identity})
        if claim and claim['invoiceId']!=identity: raise HTTPException(409, 'This room is billed through its consolidated group. Record payment against that group.')
        current = await read(name, identity)
        if current.get('invoiceIssued'): raise HTTPException(409, 'Use the existing invoice settlement ledger for this issued document.')
        stay = await booking(name, identity)
        if stay.status in {'cancelled', 'checked_out'}: raise HTTPException(409, 'This stay requires its finance reconciliation workflow.')
        if payload['sourceHash'] != current['sourceHash'] or payload['expectedRevision'] != current['revision']: raise HTTPException(409, 'Charges or receipts changed. Reload and review before recording.')
        if payload['currency'] != current['currency']: raise HTTPException(422, 'Receipt currency must match the booking.')
        if payload['amountMinor'] > current['balanceMinor']: raise HTTPException(409, 'Receipt exceeds the current outstanding charges.')
        if current['revision'] >= 1000: raise HTTPException(409, 'Receipt history needs reconciliation.')
        if payload['reference'].strip() and any(row['reference'] == payload['reference'] and row['method'] == payload['method'] for row in current['events']): raise HTTPException(409, 'This receipt reference is already recorded.')
        from app.services.kalp_hotel.receipt_collection import validate, metadata
        await validate(db,payload,[identity])
        entry = {'id': fingerprint([identity, payload['requestKey']]), 'requestKey': payload['requestKey'], 'requestFingerprint': signature,
                 'amountMinor': payload['amountMinor'], 'currency': payload['currency'], 'method': payload['method'],
                 'reference': payload['reference'], 'note': payload['note'], 'actorId': actor, 'createdAt': datetime.now(UTC)}
        entry.update(metadata(payload))
        # The revision condition also protects against a concurrent/expired-lock
        # writer. Receipt, replay fingerprint and revision commit together.
        selector = {'_id': identity, 'revision': current['revision']} if current['revision'] else {
            '_id': identity, '$or': [{'revision': 0}, {'revision': {'$exists': False}}]}
        try:
            result = await db['hotel_booking_advances'].update_one(selector, {'$push': {'events': entry}, '$inc': {'revision': 1},
                '$set': {'updatedAt': datetime.now(UTC)}, '$setOnInsert': {'bookingId': identity}}, upsert=not existing)
        except DuplicateKeyError:
            raise HTTPException(409, 'Payment history changed. Reload before recording this receipt again.') from None
        if not result.matched_count and result.upserted_id is None:
            raise HTTPException(409, 'Payment history changed. Reload before recording this receipt again.')
        return await read(name, identity)


async def allocations(name, identity, invoice):
    """Called under the invoice lock, before issuance. No mutation here."""
    record = await database(name)['hotel_booking_advances'].find_one({'_id': identity})
    if not record:
        total = amount_minor(invoice['data']['invoice']['totals']['total_payable'])
        raise HTTPException(409, f"Full payment is required before final billing. Remaining due: {invoice['data']['currency']['code']} {total/100:.2f}. Record payment and retry.")
    events = record.get('events', [])
    currency = invoice['data']['currency']['code'].upper()
    total = amount_minor(invoice['data']['invoice']['totals']['total_payable'])
    if not events or any(row['currency'] != currency for row in events) or sum(row['amountMinor'] for row in events) != total:
        raise HTTPException(409, 'Recorded booking advances must fully match the current invoice total before issuance.')
    from app.services.kalp_hotel.receipt_collection import metadata
    return [{**metadata(row),'_id': 'advance-' + row['id'], 'invoiceId': identity, 'invoiceNumber': invoice['number'], 'kind': 'receipt',
             'amountMinor': row['amountMinor'], 'currency': currency, 'mode': 'recorded', 'method': row['method'],
             'reference': row['reference'], 'reason': row['note'], 'actorId': row['actorId'], 'createdAt': row['createdAt'],
             'requestFingerprint': row['requestFingerprint'], 'sourceHash': invoice['sourceHash'], 'bookingAdvanceId': row['id']} for row in events]
