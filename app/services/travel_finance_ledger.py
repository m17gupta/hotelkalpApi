"""Travel settlement events; shared Hotel arithmetic, separate tenant ledger."""
from datetime import datetime, UTC
from hashlib import sha256
import json
from fastapi import HTTPException
from app.core.config import get_settings
from app.services import travel_lifecycle as lifecycle
from app.services.kalp_hotel.finance_ledger import summarize
from app.services.kalp_hotel.inventory_lock import inventory_lock

COLLECTION = 'travel_finance_events'


async def state(db, invoice_id):
    await lifecycle.find(db, 'travel_bookings', invoice_id)
    invoice = await db['travel_invoices'].find_one({'_id': invoice_id, 'status': 'issued'})
    if not invoice:
        raise HTTPException(404, 'Issue and review the Travel invoice before recording settlement.')
    events = await db[COLLECTION].find({'invoiceId': invoice_id}).sort('createdAt', 1).limit(1001).to_list(length=1001)
    if len(events) > 1000:
        raise HTTPException(409, 'Invoice history requires paginated reconciliation.')
    return invoice, events


def validate_entry(invoice, events, payload, environment_id):
    if payload['mode'] == 'simulation' and environment_id != 'kalp-hospitality-local':
        raise HTTPException(403, 'Simulation entries are restricted to the isolated hospitality pilot.')
    if (payload['mode'] == 'simulation') != (payload['method'] == 'simulation'):
        raise HTTPException(422, 'Choose matching entry mode and payment method.')
    summary = summarize(invoice, events)
    if payload['source_hash'] != invoice['sourceHash'] or payload['expected_revision'] != summary['revision']:
        raise HTTPException(409, 'Finance state changed. Reload and review before recording.')
    if summary['mode'] and summary['mode'] != payload['mode']:
        raise HTTPException(409, 'Simulation and recorded funds cannot be mixed on one invoice.')
    if payload['currency'] != summary['currency']:
        raise HTTPException(422, 'Currency must match the invoice.')
    if any(e['kind'] == payload['kind'] and e['reference'] == payload['reference'] and e['method'] == payload['method'] for e in events):
        raise HTTPException(409, 'This reference is already recorded for the invoice.')
    available = {'receipt': summary['balanceMinor'], 'refund': summary['netPaidMinor'],
                 'credit': summary['invoiceMinor'] - summary['creditedMinor']}[payload['kind']]
    if payload['amount_minor'] > available:
        raise HTTPException(409, 'The entry exceeds the remaining payable, refundable or adjustable amount.')


async def read(name, invoice_id):
    invoice, events = await state(lifecycle.database(name), invoice_id)
    return {'summary': summarize(invoice, events),
            'simulationAllowed': get_settings().environment_id == 'kalp-hospitality-local',
            'events': [{k: v for k, v in event.items() if k not in {'_id', 'requestFingerprint', 'creditNoteHtml'}} for event in events]}


async def record(name, invoice_id, payload, actor):
    db = lifecycle.database(name)
    identity = sha256(json.dumps([name, invoice_id, payload['request_key']]).encode()).hexdigest()
    signature = sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    async with inventory_lock(name, 'travel'):
        invoice, events = await state(db, invoice_id)
        existing = await db[COLLECTION].find_one({'_id': identity})
        if existing:
            if existing['requestFingerprint'] != signature:
                raise HTTPException(409, 'Request key was used for different finance details.')
            return await read(name, invoice_id)
        validate_entry(invoice, events, payload, get_settings().environment_id)
        now = datetime.now(UTC)
        event = {'_id': identity, 'invoiceId': invoice_id, 'invoiceNumber': invoice['number'],
            'kind': payload['kind'], 'amountMinor': payload['amount_minor'], 'currency': payload['currency'],
            'mode': payload['mode'], 'method': payload['method'], 'reference': payload['reference'],
            'reason': payload['reason'], 'actorId': actor, 'createdAt': now,
            'requestFingerprint': signature, 'sourceHash': invoice['sourceHash']}
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                await db[COLLECTION].insert_one(event, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.finance.' + payload['kind'],
                    'recordId': identity, 'invoiceId': invoice_id, 'actorId': actor,
                    'mode': payload['mode'], 'at': now}, session=transaction)
        return await read(name, invoice_id)
