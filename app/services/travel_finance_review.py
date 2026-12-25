"""Explicit cancellation-finance sign-off against immutable invoice and ledger evidence."""
from datetime import datetime, UTC
from fastapi import HTTPException
from pydantic import Field
from app.services import travel_lifecycle as travel, travel_finance_ledger as ledger
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.reservation_groups import fingerprint


class Complete(travel.Strict):
    review_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    request_key: str = Field(pattern=r'^[A-Za-z0-9_-]{8,100}$')
    reason: str = Field(min_length=3, max_length=1000)


def financial_hash(booking, invoice, events):
    return fingerprint({'booking': str(booking['_id']), 'status': booking['status'],
        'cancellation': booking.get('cancellationExecution'), 'invoice': invoice,
        'events': sorted(events, key=lambda row: str(row['_id']))})


def review_state(booking, invoice, events):
    summary = ledger.summarize(invoice, events)
    digest = financial_hash(booking, invoice, events)
    previous = booking.get('cancellationFinanceReview') or {}
    issues = []
    if booking['status'] != 'cancelled': issues.append('Cancel the trip before completing cancellation finance review.')
    if summary['balanceMinor']: issues.append('The invoice still has an outstanding balance.')
    if summary['refundDueMinor']: issues.append('A refund is still due in the ledger.')
    if summary['creditedMinor'] and (invoice['data']['invoice'].get('tax') or {}).get('enabled', True):
        issues.append('GST credits require the separate tax correction review.')
    for event in events:
        if event['kind'] != 'credit': continue
        note = event.get('creditNote')
        if not note:
            issues.append('A balance adjustment has no linked credit document. Reconcile it before sign-off.')
            continue
        if (note.get('invoiceId') != str(invoice['_id']) or note.get('sourceHash') != invoice['sourceHash']
            or note.get('amountMinor') != event['amountMinor'] or note.get('number') != event['reference']
            or note.get('mode') != event['mode'] or note.get('currency') != event['currency']
            or note.get('documentHash') != fingerprint({key: value for key, value in note.items() if key != 'documentHash'})):
            issues.append('A credit document differs from its ledger entry. Reconcile it before sign-off.')
    status = 'complete' if previous.get('reviewHash') == digest else 'needs_review' if previous else 'pending'
    if booking['status'] != 'cancelled': status = 'not_applicable'
    return {'status': status, 'review_hash': digest, 'can_complete': not issues and status != 'complete',
        'issues': list(dict.fromkeys(issues)), 'summary': summary,
        'previous': {key: previous.get(key) for key in ('reason', 'completedAt', 'mode')} if previous else None}


async def read(name, identity):
    db = travel.database(name)
    booking = await travel.find(db, 'travel_bookings', identity)
    invoice, events = await ledger.state(db, identity)
    result = review_state(booking, invoice, events)
    plans = await db['travel_hotel_allocation_plans'].find({'booking_id': identity}).limit(101).to_list(length=101)
    if len(plans) > 100: raise HTTPException(409, 'Trip allocation history needs paginated review.')
    if any(plan['status'] in {'planned', 'reserved'} for plan in plans):
        result['issues'].append('Linked Hotel stays still need cancellation or reconciliation.')
    groups = [plan['reservation']['group_id'] for plan in plans if plan.get('reservation')]
    children = [key for plan in plans for key in (plan.get('reservation') or {}).get('booking_ids', [])]
    if groups and await db['hotel_invoices'].find_one({'status': 'issued', '$or': [
        {'groupId': {'$in': groups}}, {'bookingId': {'$in': children}}, {'_id': {'$in': children}}]}):
        result['issues'].append('Linked Hotel invoices require separate finance reconciliation before this review can close.')
    if result['issues']:
        result['can_complete'] = False
        if result['status'] == 'complete': result['status'] = 'needs_review'
    return result


async def complete(name, identity, payload, actor):
    db = travel.database(name)
    async with inventory_lock(name, 'travel'):
        current = await read(name, identity)
        booking = await travel.find(db, 'travel_bookings', identity)
        previous = booking.get('cancellationFinanceReview') or {}
        signature = fingerprint(payload.model_dump(mode='json'))
        if payload.review_hash != current['review_hash']:
            raise HTTPException(409, 'Financial evidence changed. Reload and review it again.')
        if previous.get('signature') == signature and current['status'] == 'complete': return current
        if previous.get('requestKey') == payload.request_key:
            raise HTTPException(409, 'Review key was already used. Begin a fresh review.')
        if not current['can_complete']:
            raise HTTPException(409, '; '.join(current['issues']) or 'This financial evidence has already been reviewed.')
        value = {'reviewHash': current['review_hash'], 'requestKey': payload.request_key, 'signature': signature,
            'reason': payload.reason, 'mode': current['summary']['mode'], 'completedAt': datetime.now(UTC).isoformat(),
            'completedBy': actor}
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                await db['travel_bookings'].update_one({'_id': identity}, {'$set': {'cancellationFinanceReview': value}}, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.cancellation.finance_review_completed',
                    'bookingId': identity, 'actorId': actor, 'review': value, 'at': value['completedAt']}, session=transaction)
        return await read(name, identity)
