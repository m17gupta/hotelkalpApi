"""Customer quote review shares the invoice calculator; issuing invoices remains separate."""
from app.services import travel_invoices as invoices
from app.services import travel_lifecycle as lifecycle
from app.services.kalp_hotel.inventory_lock import inventory_lock
from app.services.kalp_hotel.reservation_groups import fingerprint
from datetime import datetime, timedelta, UTC
from bson import ObjectId
from fastapi import HTTPException
from pydantic import Field
from typing import Annotated

Text = Annotated[str, Field(min_length=1, max_length=1000)]


class PublishOffer(lifecycle.Strict):
    request_key: str = Field(min_length=8, max_length=80, pattern=r'^[A-Za-z0-9_-]+$')
    review_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    inclusions: list[Text] = Field(min_length=1, max_length=30)
    exclusions: list[Text] = Field(min_length=1, max_length=30)
    terms: str = Field(min_length=10, max_length=5000)
    valid_hours: int = Field(default=48, ge=1, le=168)


def offer_public(doc):
    result = {key: doc[key] for key in ('id', 'booking_id', 'version', 'status', 'pricing', 'inclusions', 'exclusions', 'terms', 'expires_at', 'content_hash')}
    if result['status'] == 'offered' and datetime.now(UTC) >= datetime.fromisoformat(doc['expires_at']):
        result['status'] = 'expired'
    if doc.get('accepted_at'): result['accepted_at'] = doc['accepted_at']
    return result


async def publish(name, booking_id, payload, actor, tenant_id):
    db = lifecycle.database(name)
    offer_id = fingerprint({'booking': booking_id, 'request': payload.request_key})
    signature = fingerprint(payload.model_dump(mode='json'))
    async with inventory_lock(name, 'travel'):
        booking = await lifecycle.find(db, 'travel_bookings', booking_id)
        owner = booking.get('portalCustomerId')
        if not owner or not ObjectId.is_valid(owner) or not await db['customers'].find_one({'_id': ObjectId(owner), 'tenant_id': str(tenant_id), 'role': 'customer', 'status': 'active'}):
            raise HTTPException(409, 'Link an active website customer before publishing an offer.')
        existing = await db['travel_customer_quotes'].find_one({'_id': offer_id})
        if existing:
            if existing.get('request_hash') != signature:
                raise HTTPException(409, 'This offer request key was already used with different content.')
            return offer_public(existing)
        if booking['status'] not in {'draft', 'quoted'}:
            raise HTTPException(409, 'Prepare an offer from a draft or quoted booking.')
        reviewed = await preview(name, booking_id)
        if reviewed['review_hash'] != payload.review_hash:
            raise HTTPException(409, 'Pricing or billing settings changed. Review the customer quote again.')
        if not reviewed['departure_date'] or not reviewed['return_date']:
            raise HTTPException(422, 'Set the travel dates before publishing an offer.')
        head = await db['travel_customer_quote_heads'].find_one({'_id': booking_id})
        current = await db['travel_customer_quotes'].find_one({'_id': head['offer_id']}) if head else None
        if current and current['status'] == 'accepted':
            raise HTTPException(409, 'An accepted offer needs a change workflow; do not replace it silently.')
        now = datetime.now(UTC)
        pricing = {key: value for key, value in reviewed.items() if key not in {'review_hash', 'status', 'customer_visible'}}
        doc = {'_id': offer_id, 'id': offer_id, 'booking_id': booking_id, 'version': (head or {}).get('version', 0)+1,
            'status': 'offered', 'pricing': pricing, 'inclusions': payload.inclusions, 'exclusions': payload.exclusions,
            'terms': payload.terms, 'expires_at': (now+timedelta(hours=payload.valid_hours)).isoformat(),
            'portalCustomerId': owner, 'source_hash': payload.review_hash, 'request_hash': signature,
            'createdAt': now.isoformat(), 'createdBy': actor}
        doc['content_hash'] = fingerprint({key: doc[key] for key in ('id', 'pricing', 'inclusions', 'exclusions', 'terms', 'expires_at')})
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                if current:
                    await db['travel_customer_quotes'].update_one({'_id': current['_id']}, {'$set': {'status': 'superseded'}}, session=transaction)
                await db['travel_customer_quotes'].insert_one(doc, session=transaction)
                await db['travel_customer_quote_heads'].replace_one({'_id': booking_id}, {'_id': booking_id, 'offer_id': offer_id, 'version': doc['version']}, upsert=True, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.customer_quote.offered', 'bookingId': booking_id,
                    'recordId': offer_id, 'version': doc['version'], 'actorId': actor, 'at': now.isoformat()}, session=transaction)
        return offer_public(doc)


async def current_offer(db, booking, customer_id=None):
    head = await db['travel_customer_quote_heads'].find_one({'_id': str(booking['_id'])})
    if not head: return None
    query = {'_id': head['offer_id'], 'booking_id': str(booking['_id'])}
    if customer_id:
        if booking.get('portalCustomerId') != customer_id: raise HTTPException(404, 'Booking not found.')
        query['portalCustomerId'] = customer_id
    doc = await db['travel_customer_quotes'].find_one(query)
    if not doc: return None
    result = offer_public(doc)
    if result['status'] == 'offered' and result['pricing']['booking_revision'] != booking['revision']:
        result['status'] = 'review_required'
    return result


async def accept(name, booking_id, offer_id, content_hash, customer_id):
    db = lifecycle.database(name)
    async with inventory_lock(name, 'travel'):
        booking = await db['travel_bookings'].find_one({'_id': booking_id, 'portalCustomerId': customer_id})
        offer = await db['travel_customer_quotes'].find_one({'_id': offer_id, 'booking_id': booking_id, 'portalCustomerId': customer_id})
        if not booking or not offer: raise HTTPException(404, 'Offer not found in your account.')
        if content_hash != offer['content_hash']: raise HTTPException(409, 'Review the current offer before accepting.')
        if offer['status'] == 'accepted': return offer_public(offer)
        head = await db['travel_customer_quote_heads'].find_one({'_id': booking_id})
        if not head or head['offer_id'] != offer_id or offer_public(offer)['status'] != 'offered':
            raise HTTPException(409, 'This offer is expired or no longer current.')
        reviewed = await preview(name, booking_id)
        if reviewed['review_hash'] != offer['source_hash']:
            raise HTTPException(409, 'Booking or billing details changed. Ask the team for a reviewed offer.')
        now = datetime.now(UTC).isoformat()
        async with await db.client.start_session() as transaction:
            async with transaction.start_transaction():
                await db['travel_customer_quotes'].update_one({'_id': offer_id, 'status': 'offered'},
                    {'$set': {'status': 'accepted', 'accepted_at': now, 'accepted_by': customer_id}}, session=transaction)
                await db['audit_events'].insert_one({'action': 'travel.customer_quote.accepted', 'bookingId': booking_id,
                    'recordId': offer_id, 'actorId': customer_id, 'at': now}, session=transaction)
        return offer_public(offer | {'status': 'accepted', 'accepted_at': now})


def customer_projection(snapshot, booking):
    invoice = snapshot['data']['invoice']
    return {'booking_id': str(booking['_id']), 'booking_revision': booking['revision'],
        'title': booking['title'], 'departure_date': booking.get('departure_date'),
        'return_date': booking.get('return_date'), 'travelers_count': len(booking['travelers']),
        'currency': booking['currency'], 'items': invoice['items'], 'tax': invoice['tax'],
        'totals': invoice['totals'], 'review_hash': snapshot['sourceHash'],
        'status': 'preview', 'customer_visible': False}


async def preview(name, booking_id):
    snapshot = await invoices.snapshot(name, booking_id, quote_preview=True)
    return customer_projection(snapshot, snapshot['quoteBooking'])


async def guard_booking_change(name, db, prior, proposed):
    """Called under the Travel lock before saving a portal booking."""
    if not prior.get('portalCustomerId'):
        return
    head = await db['travel_customer_quote_heads'].find_one({'_id': str(prior['_id'])})
    offer = await db['travel_customer_quotes'].find_one({
        '_id': head['offer_id'], 'booking_id': str(prior['_id']),
        'portalCustomerId': prior['portalCustomerId']}) if head else None
    accepted = offer and offer.get('status') == 'accepted'
    confirming = prior['status'] in {'draft', 'quoted'} and proposed['status'] == 'confirmed'
    if confirming and not accepted:
        raise HTTPException(409, 'The website customer must accept the current offer before trip confirmation.')
    if not accepted:
        return
    protected = ('customer_id', 'title', 'departure_date', 'return_date', 'travelers',
                 'currency', 'base_amount_minor', 'adjustments', 'itinerary_days')
    if any(proposed.get(key) != prior.get(key) for key in protected):
        raise HTTPException(409, 'This customer accepted an offer. Use a reviewed change workflow before changing its trip or price.')
    if confirming:
        reviewed = await preview(name, str(prior['_id']))
        # Revision and staff notes may change without changing the customer agreement.
        agreed = offer['pricing']
        if any(reviewed.get(key) != value for key, value in agreed.items() if key != 'booking_revision'):
            raise HTTPException(409, 'Customer pricing or billing details changed after acceptance. Review the agreement before confirmation.')


async def invoice_agreement(db, booking, data):
    """Check the current owned agreement against already-calculated invoice data."""
    owner = booking.get('portalCustomerId')
    if not owner:
        return None
    head = await db['travel_customer_quote_heads'].find_one({'_id': str(booking['_id'])})
    offer = await db['travel_customer_quotes'].find_one({
        '_id': head['offer_id'], 'booking_id': str(booking['_id']),
        'portalCustomerId': owner}) if head else None
    if not offer or offer.get('status') != 'accepted':
        raise HTTPException(409, 'A current customer-accepted offer is required before invoicing this website trip.')
    reviewed = customer_projection({'data': data, 'sourceHash': ''}, booking)
    fields = ('booking_id', 'title', 'departure_date', 'return_date', 'travelers_count',
              'currency', 'items', 'tax', 'totals')
    if any(key not in offer.get('pricing', {}) or reviewed[key] != offer['pricing'][key] for key in fields):
        raise HTTPException(409, 'Invoice pricing differs from the accepted offer. Resolve the agreement before billing.')
    return {key: offer[key] for key in ('id', 'version', 'content_hash', 'accepted_at',
                                       'terms', 'inclusions', 'exclusions')}
