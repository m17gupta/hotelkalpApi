"""Commercial, non-GST credit documents and their ledger entry commit together."""
from datetime import datetime, UTC
from copy import deepcopy
from html import escape
from decimal import Decimal
from typing import Literal
from fastapi import HTTPException
from pydantic import Field
from pymongo import ReturnDocument
from app.core.config import get_settings
from app.services import travel_lifecycle as travel, travel_finance_ledger as ledger
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.reservation_groups import fingerprint


class Credit(travel.Strict):
    amount_minor: int = Field(strict=True, gt=0, le=100_000_000_000)
    reason: str = Field(min_length=3, max_length=1000)
    mode: Literal['simulation', 'recorded']
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')


class Issue(Credit):
    review_hash: str = Field(pattern=r'^[a-f0-9]{64}$')


def document(invoice, events, payload, environment_id):
    tax = invoice['data']['invoice'].get('tax') or {}
    if tax.get('enabled', True) or any(tax.get(key + '_amount', 0) for key in ('cgst', 'sgst', 'igst')):
        raise HTTPException(422, 'GST credit notes require a separate tax correction workflow. This commercial credit note supports invoices with tax disabled only.')
    entry = {'kind': 'credit', 'amount_minor': payload.amount_minor, 'mode': payload.mode,
        'method': 'simulation' if payload.mode == 'simulation' else 'other', 'currency': 'INR',
        'reference': 'credit-note:' + payload.request_key, 'reason': payload.reason,
        'request_key': payload.request_key, 'source_hash': invoice['sourceHash'], 'expected_revision': len(events)}
    ledger.validate_entry(invoice, events, entry, environment_id)
    client = invoice['data']['invoice']['client']
    business = invoice['data']['business']
    return {'number': 'DRAFT', 'date': datetime.now(UTC).date().isoformat(), 'mode': payload.mode,
        'invoiceNumber': invoice['number'], 'invoiceDate': invoice['data']['invoice']['date'],
        'invoiceId': str(invoice['_id']), 'sourceHash': invoice['sourceHash'], 'currency': 'INR',
        'amountMinor': payload.amount_minor, 'reason': payload.reason,
        'business': {key: business.get(key, '') for key in ('name', 'address_line1', 'city', 'email', 'phone')},
        'customer': {key: client.get(key, '') for key in ('name', 'address_line1', 'email', 'phone')},
        'taxAdjustment': False}


def render(note):
    esc = lambda value: escape(str(value), quote=True)
    amount = f"INR {Decimal(note['amountMinor']) / 100:,.2f}"
    party = lambda value: '<br>'.join(esc(value[key]) for key in ('name', 'address_line1', 'city', 'email', 'phone') if value.get(key))
    return f'''<!doctype html><html><head><meta charset="utf-8"><style>
    @page{{size:A4;margin:20mm}}body{{font:14px Arial,sans-serif;color:#263c32;line-height:1.6}}h1{{font-size:28px;margin:0}}header{{border-bottom:2px solid #263c32;padding-bottom:20px}}.parties{{display:flex;gap:35px;margin:25px 0}}.parties>div{{flex:1;overflow-wrap:anywhere}}table{{width:100%;border-collapse:collapse;margin:24px 0}}td,th{{padding:12px;text-align:left;border-bottom:1px solid #ccc}}.reason{{white-space:pre-wrap;overflow-wrap:anywhere}}footer{{font-size:12px;margin-top:35px;color:#536459}}.notice{{padding:10px;background:#edf2ec;font-weight:bold}}</style></head><body>
    <header><h1>Commercial credit note</h1><p>{esc(note['number'])} · {esc(note['date'])}</p></header>
    {'<p class="notice">LOCAL SIMULATION — no real funds moved</p>' if note['mode']=='simulation' else ''}
    <div class="parties"><div><strong>From</strong><br>{party(note['business'])}</div><div><strong>Credit to</strong><br>{party(note['customer'])}</div></div>
    <p>Original invoice: <strong>{esc(note['invoiceNumber'])}</strong><br>Invoice date: {esc(note['invoiceDate'])}</p>
    <table><tr><th>Adjustment</th><th>Credit amount</th></tr><tr><td>Commercial invoice credit</td><td><strong>{esc(amount)}</strong></td></tr></table>
    <h3>Reason</h3><p class="reason">{esc(note['reason'])}</p><footer>This document records a commercial credit against the referenced invoice. It does not adjust GST or prove that a refund was paid. The original invoice remains unchanged. Payment refunds are recorded separately.</footer></body></html>'''


async def preview(name, invoice_id, payload):
    invoice, events = await ledger.state(travel.database(name), invoice_id)
    note = document(invoice, events, payload, get_settings().environment_id)
    return {'data': note, 'html': render(note), 'review_hash': fingerprint({'note': note, 'events': events})}


async def list_notes(name, invoice_id):
    invoice, events = await ledger.state(travel.database(name), invoice_id)
    return {'items': [{'id': str(event['_id']), 'data': event['creditNote']} for event in events if event.get('creditNote')],
        'summary': ledger.summarize(invoice, events), 'simulationAllowed': get_settings().environment_id == 'kalp-hospitality-local',
        'supported': not bool((invoice['data']['invoice'].get('tax') or {}).get('enabled', True))}


async def issue(name, invoice_id, payload, actor):
    db = travel.database(name)
    identity = fingerprint({'invoice': invoice_id, 'creditNoteKey': payload.request_key})
    signature = fingerprint(payload.model_dump(mode='json'))
    async with inventory_lock(name, 'travel'):
        invoice, events = await ledger.state(db, invoice_id)
        previous = await db[ledger.COLLECTION].find_one({'_id': identity, 'invoiceId': invoice_id})
        if previous:
            if previous.get('requestFingerprint') != signature: raise HTTPException(409, 'Credit-note key was used for different details.')
            return {'id': identity, 'data': previous['creditNote']}
        note = document(invoice, events, payload, get_settings().environment_id)
        if payload.review_hash != fingerprint({'note': note, 'events': events}):
            raise HTTPException(409, 'Invoice or settlement changed. Review the credit note again.')
        now = datetime.now(UTC)
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                counter = await db['travel_invoice_counters'].find_one_and_update({'_id': f'commercial-credit:{now.year}'},
                    {'$inc': {'value': 1}}, upsert=True, return_document=ReturnDocument.AFTER, session=transaction)
                note = deepcopy(note) | {'number': f'TCN-{now.year}-{counter["value"]:06d}', 'issuedAt': now.isoformat()}
                if any(event['kind'] == 'credit' and event['reference'] == note['number'] for event in events):
                    raise HTTPException(409, 'This credit number already appears in settlement history. Reconcile the number series first.')
                await db['travel_invoice_numbers'].insert_one({'_id': note['number'], 'bookingId': invoice_id,
                    'series': 'commercial-credit', 'period': str(now.year), 'sequence': counter['value']}, session=transaction)
                note['documentHash'] = fingerprint(note)
                event = {'_id': identity, 'invoiceId': invoice_id, 'invoiceNumber': invoice['number'], 'kind': 'credit',
                    'amountMinor': payload.amount_minor, 'currency': 'INR', 'mode': payload.mode,
                    'method': 'simulation' if payload.mode == 'simulation' else 'other', 'reference': note['number'],
                    'reason': payload.reason, 'actorId': actor, 'createdAt': now, 'requestFingerprint': signature,
                    'sourceHash': invoice['sourceHash'], 'creditNote': note, 'creditNoteHtml': render(note)}
                await db[ledger.COLLECTION].insert_one(event, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.credit_note.issued', 'recordId': identity,
                    'invoiceId': invoice_id, 'number': note['number'], 'actorId': actor, 'at': now}, session=transaction)
        return {'id': identity, 'data': note}


async def read_html(name, invoice_id, identity):
    await ledger.state(travel.database(name), invoice_id)
    event = await travel.database(name)[ledger.COLLECTION].find_one({'_id': identity, 'invoiceId': invoice_id, 'creditNote': {'$exists': True}})
    if not event: raise HTTPException(404, 'Credit note not found on this invoice.')
    return event['creditNoteHtml']
