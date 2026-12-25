"""Tenant-scoped operator quotes and atomic order/stock commits.

Uses the same catalog, shipping, tax and inventory records as checkout. There
are no payment-provider calls or customer messages in this workflow.
"""
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from bson import ObjectId
from fastapi import HTTPException
from app.services.commerce_customers import addresses, digest, identity_query, revision
from app.services.commerce_cart import canonical_cart_item, _object_filter
from app.services.commerce_checkout import _shipping_amount, _tax_amount, _commerce_config
from app.services.kalp_hotel.transaction_support import transaction_support
from app.api.routes.mobile_workspace import public


def order_query(tenant_id, identity):
    return identity_query(tenant_id, identity)


async def order_or_404(db, tenant_id, identity, session=None):
    row = await db['commerce_orders'].find_one(order_query(tenant_id, identity), session=session)
    if not row: raise HTTPException(404, 'Order not found in this business.')
    return row


def public_order(row):
    hidden = {'orderAccessToken', 'sessionId', 'guestSessionId', 'lastOperatorEdit', 'operatorCreateReceipt'}
    return {**public({key: value for key, value in row.items() if key not in hidden}), 'version': digest(row)}


async def claim_payment_snapshot(db, row):
    """Close monetary editing before another workflow starts a payment attempt."""
    if row.get('source') != 'operator': return row
    from pymongo import ReturnDocument
    return await db['commerce_orders'].find_one_and_update({'_id':row['_id'],'tenant_id':row['tenant_id']},
        {'$set':{'paymentInitiatedAt':datetime.now(UTC)}},return_document=ReturnDocument.AFTER)


def saved_address(customer, identity):
    address = next((row for row in addresses(customer) if row['id'] == identity), None)
    if not address: raise HTTPException(422, 'Choose a saved address belonging to this customer.')
    value = {
        'firstName': address.get('firstName') or customer.get('name') or customer.get('first_name') or '',
        'lastName': address.get('lastName') or '', 'phone': address.get('phone') or customer.get('phone') or '',
        'address1': address.get('street') or address.get('address1') or '',
        'address2': address.get('addressLine2') or address.get('address2') or '',
        'city': address.get('city') or '', 'state': address.get('state') or '',
        'postalCode': address.get('zipCode') or address.get('postalCode') or '',
        'countryCode': address.get('country') or address.get('countryCode') or '',
    }
    from app.services.business_profile import COUNTRIES
    if not all(value[key].strip() for key in ('firstName', 'address1', 'city', 'postalCode')) or value['countryCode'] not in COUNTRIES:
        raise HTTPException(422, 'Complete the saved customer address: name, street, city, postal code and country are required.')
    return value


async def snapshot(db, tenant_id, payload, inventory_granted, session=None, *, wholesale=False):
    customer = await db['customers'].find_one(identity_query(tenant_id, payload['customerId']), session=session)
    if not customer or customer.get('status', 'active') != 'active':
        raise HTTPException(422, 'Choose an active saved customer in this business.')
    from app.services.commerce_offline import resolve_fulfillment, validate_payment, order_options
    fulfillment = await resolve_fulfillment(db, payload, session=session, contact={
        'name': customer.get('name') or customer.get('first_name') or '',
        'phone': customer.get('phone') or '', 'email': customer.get('contactEmail') or customer.get('email') or ''})
    pickup = fulfillment['fulfillmentMethod'] == 'pickup'
    options = await order_options(db, session=session)
    payload = {**payload, 'paymentMethod': payload.get('paymentMethod') or options['defaultPaymentMethods'][fulfillment['fulfillmentMethod']]}
    shipping = None if pickup else saved_address(customer, payload.get('shippingAddressId'))
    billing = saved_address(customer, payload['billingAddressId']) if payload.get('billingAddressId') else shipping
    commerce = await _commerce_config(db.name, session=session)
    enabled = inventory_granted and (commerce.get('inventory') or {}).get('trackingEnabled') is not False
    from app.repositories.commerce.provider import manual_payment_methods
    methods = await manual_payment_methods(db.name, session=session)
    if not any(row.get('id') == payload['paymentMethod'] and row.get('enabled') is True for row in methods):
        raise HTTPException(422, 'Choose an enabled offline payment method configured by this business.')
    await validate_payment(db.name, payload['paymentMethod'], str(tenant_id))
    from app.services.commerce.customer_rates import applicable, apply_rate
    rates = await applicable(db, tenant_id, customer['_id'], session=session, wholesale=wholesale)
    items = []
    seen = set()
    for line in payload['items']:
        identity = (line['productId'], line['variantId'])
        if identity in seen: raise HTTPException(422, 'Each variant may appear once; combine its quantity.')
        seen.add(identity)
        product = await db['commerce_products'].find_one(_object_filter(line['productId']), session=session)
        variant = await db['commerce_variants'].find_one(_object_filter(line['variantId']), session=session)
        from decimal import Decimal, InvalidOperation
        try:
            price = Decimal(str((variant or {}).get('price')))
            if not price.is_finite() or price < 0: raise InvalidOperation
        except (InvalidOperation, ValueError):
            raise HTTPException(422, 'Every selected variant needs a valid saved price.') from None
        if (product or {}).get('tenant_id') not in (None, str(tenant_id)) or (variant or {}).get('tenant_id') not in (None, str(tenant_id)):
            raise HTTPException(404, 'Product or variant does not belong to this business.')
        item = await canonical_cart_item(db.name, line, inventory_enabled=enabled, session=session, check_stock=False)
        apply_rate(item, rates)
        item['lineTotalMinor'] = item['unitPriceMinor'] * item['quantity']
        if not item.get('variantId'): raise HTTPException(422, 'Every order line requires a saved variant.')
        if item['currency'] not in {'USD','INR','EUR','GBP','CAD','AUD','NZD','AED','SGD','CHF'}:
            raise HTTPException(422, 'This order workflow currently supports configured two-decimal currencies only.')
        items.append(item)
    currencies = {item['currency'] for item in items}
    if len(currencies) != 1: raise HTTPException(422, 'All order lines must have the same saved currency.')
    currency = next(iter(currencies))
    blueprint = await db['business_blueprints_v2'].find_one({'tenant.id':str(tenant_id)}, session=session) or {}
    business_currency = (blueprint.get('localization') or {}).get('defaultCurrency')
    if not business_currency or currency != business_currency:
        raise HTTPException(422, 'The selected product prices must use the saved business currency. Historical prices are not converted or relabelled.')
    subtotal = sum(item['unitPriceMinor'] * item['quantity'] for item in items)
    shipping_minor, shipping_method = (0, 'pickup') if pickup else await _shipping_amount(db.name, subtotal, shipping, currency, session=session)
    tax, inclusive = await _tax_amount(db.name, subtotal + shipping_minor, fulfillment['pickupLocation'] if pickup else shipping, session=session)
    pricing = dict(subtotalMinor=subtotal, discountMinor=0, shippingMinor=shipping_minor, taxMinor=tax,
        totalMinor=subtotal + shipping_minor + (0 if inclusive else tax), currency=currency, taxInclusive=inclusive)
    for field in ('subtotal','discount','shipping','tax','total'): pricing[field] = pricing[field+'Minor'] / 100
    return {'customerId': str(customer['_id']), 'customerVersion': revision(customer),
        'customerName': customer.get('name') or '', 'email': customer.get('contactEmail', customer.get('email', '')),
        'customerGstin': customer.get('gstin') or '', 'shippingAddress': shipping, 'billingAddress': billing,
        **fulfillment, 'items': items, 'pricing': pricing, 'shippingMethod': shipping_method,
        'paymentMethod': payload['paymentMethod'], 'notes': payload['notes'],
        'shippingAddressId': None if pickup else payload.get('shippingAddressId'), 'billingAddressId': payload.get('billingAddressId'),
        'priceBasis': 'customer_rates' if any('rateAssignmentId' in i for i in items) else 'saved_catalog'}


async def create_quote(db, tenant_id, actor_id, payload, inventory_granted, *, wholesale=False):
    original = None
    if payload.get('orderId'):
        original = await order_or_404(db, tenant_id, payload['orderId'])
        await require_editable(db, original, payload)
    value = await snapshot(db, tenant_id, payload, inventory_granted, wholesale=wholesale)
    # Quotes do not reserve stock; commit checks all quantities atomically.
    for item in value['items']:
        if item['stockTracked']:
            variant = await db['commerce_variants'].find_one(_object_filter(item['variantId']))
            reserved = sum(int(line['quantity']) for line in (original or {}).get('items',[]) if line.get('variantId')==item['variantId'] and line.get('stockTracked'))
            if not variant or int(variant.get('stock') or 0) + reserved < item['quantity']:
                raise HTTPException(409, 'Insufficient current stock. Adjust the quantity and review again.')
    now = datetime.now(UTC)
    row = {'_id': str(uuid4()), 'tenantId': str(tenant_id), 'actorId': str(actor_id), 'source': 'operator',
        'input': payload, 'snapshot': value, 'checksum': digest(value), 'status': 'active',
        'createdAt': now, 'expiresAt': now + timedelta(minutes=15)}
    await db['commerce_checkout_quotes'].insert_one(row)
    return {**public(row), 'input': None}


async def edit_reason(db, row, session=None):
    if row.get('source') != 'operator': return 'Imported and historical orders retain their saved item and address snapshots; notes can be edited.'
    if row.get('status') not in {'confirmed','pending_payment'} or row.get('paymentStatus') != 'pending' or int(row.get('paid_minor') or 0) or int(row.get('refunded_minor') or 0):
        return 'Item and address edits close after payment or a lifecycle transition.'
    if row.get('paymentInitiatedAt') or row.get('invoice_number') or row.get('invoice_issued_at'):
        return 'Payment or invoicing has started; the saved order snapshot is preserved.'
    if row.get('fulfillmentStatus') != 'unfulfilled' or any(int(value or 0) for value in (row.get('fulfillmentAllocatedQuantities') or {}).values()):
        return 'Fulfillment has started; the saved order snapshot is preserved.'
    ids = [str(row['_id']), row['_id']]
    for collection, field in (('commerce_payment_intents','orderId'),('commerce_invoices','order_id'),('commerce_fulfillments','order_id')):
        if await db[collection].find_one({field:{'$in':ids}}, session=session):
            return 'Payment, invoice or fulfillment records exist; the saved order snapshot is preserved.'
    return ''


async def require_editable(db, row, payload, session=None):
    reason = await edit_reason(db, row, session)
    if reason: raise HTTPException(409, reason)
    if digest(row) != payload.get('version'): raise HTTPException(409, 'Order changed. Reload before editing its items or addresses.')
    if payload['paymentMethod'] != row.get('paymentMethod'): raise HTTPException(422, 'The saved payment method cannot be changed in an order edit.')


async def restore_for_edit(db, row, session, now):
    rows = await db['commerce_inventory_reservations'].find({'tenantId': row['tenant_id'], 'orderId': str(row['_id']),
        'status': {'$in':['reserved','consumed']}}, session=session).to_list(length=None)
    # Exactly the stock represented by the saved order may be reconciled.
    expected = {i['variantId']: int(i['quantity']) for i in row['items'] if i.get('stockTracked')}
    actual = {}
    for item in rows: actual[item['variantId']] = actual.get(item['variantId'],0) + int(item['quantity'])
    if expected != actual: raise HTTPException(409, 'The saved stock history needs reconciliation before this order can be edited.')
    for item in rows:
        result = await db['commerce_variants'].update_one(_object_filter(item['variantId']), {'$inc':{'stock':item['quantity']}, '$set':{'updatedAt':now}}, session=session)
        if result.matched_count != 1: raise HTTPException(409, 'An original variant is unavailable; stock history cannot be reconciled.')
        await db['commerce_inventory_reservations'].update_one({'_id':item['_id']},
            {'$set':{'status':'restocked','restockedAt':now,'restockReason':'operator_order_edit'}}, session=session)


async def commit_order(db, tenant_id, actor_id, payload, inventory_granted, key, *, wholesale=False):
    tenant_id, actor_id = str(tenant_id), str(actor_id)
    request_hash = digest(payload)
    receipt_id = digest([tenant_id, actor_id, key])
    async def replay(transaction=None):
        receipt = await db['commerce_operator_receipts'].find_one({'_id':receipt_id,'tenantId':tenant_id,'actorId':actor_id},session=transaction)
        if receipt:
            if receipt['hash'] != request_hash: raise HTTPException(409, 'This save key belongs to a different order review.')
            return public_order(await order_or_404(db,tenant_id,receipt['orderId'],transaction))
    previous = await replay()
    if previous: return previous
    support = await transaction_support(db)
    if not support['supported']:
        raise HTTPException(503, 'Order creation needs a transaction-capable database so the order and stock save together. No order or stock change was saved.')

    async def commit(transaction):
        previous = await replay(transaction)
        if previous: return previous
        quote = await db['commerce_checkout_quotes'].find_one({'_id': payload['quoteId'], 'tenantId': tenant_id,
            'actorId': actor_id, 'source': 'operator'}, session=transaction)
        if not quote: raise HTTPException(404, 'Order review not found for this operator and business.')
        expiry = quote['expiresAt'].replace(tzinfo=UTC)
        if quote['status'] != 'active' or expiry <= datetime.now(UTC) or payload['quoteChecksum'] != quote['checksum']:
            raise HTTPException(409, 'Order review expired or was already used. Review the order again.')
        original = None
        if quote['input'].get('orderId'):
            original = await order_or_404(db,tenant_id,quote['input']['orderId'],transaction)
            await require_editable(db,original,quote['input'],transaction)
        oid = original['_id'] if original else ObjectId(receipt_id[:24])
        value = await snapshot(db, tenant_id, quote['input'], inventory_granted, session=transaction, wholesale=wholesale)
        if digest(value) != quote['checksum']:
            raise HTTPException(409, 'Customer, prices or business settings changed. Review the order again.')
        now = datetime.now(UTC)
        order_id = str(oid)
        if original: await restore_for_edit(db, original, transaction, now)
        # Serialize settings edits with this reviewed pricing snapshot.
        await db['business_blueprints_v2'].update_one({}, {'$inc':{'operatorOrderFence':1}}, session=transaction)
        await db['commerce_tax_profiles'].update_many({'status':'active'}, {'$inc':{'operatorOrderFence':1}}, session=transaction)
        reservation_ids = []
        cod = value['paymentMethod'] in {'cod', 'cash_on_delivery', 'cash'}
        # Touch canonical catalog and customer rows as well as stock: concurrent
        # edits invalidate this transaction instead of committing stale snapshots.
        await db['customers'].update_one(identity_query(tenant_id, value['customerId']), {'$inc': {'operatorOrderFence': 1}}, session=transaction)
        for item in value['items']:
            await db['commerce_products'].update_one(_object_filter(item['productId']), {'$inc': {'operatorOrderFence': 1}}, session=transaction)
            query = _object_filter(item['variantId'])
            if item['stockTracked']: query['stock'] = {'$gte': item['quantity']}
            result = await db['commerce_variants'].update_one(query,
                {'$inc': {'stock': -item['quantity'] if item['stockTracked'] else 0, 'operatorOrderFence': 1}, '$set': {'updatedAt': now}}, session=transaction)
            if result.matched_count != 1: raise HTTPException(409, 'Stock changed. Review the quantity before saving again.')
            if item.get('priceRevisionId'):
                await db['commerce_price_revisions'].update_one(_object_filter(item['priceRevisionId']), {'$inc': {'operatorOrderFence': 1}}, session=transaction)
            if item['stockTracked']:
                rid = ObjectId(); reservation_ids.append(str(rid))
                await db['commerce_inventory_reservations'].insert_one({'_id': rid, 'tenantId': tenant_id,
                    'orderId': order_id, 'variantId': item['variantId'], 'quantity': item['quantity'],
                    'status': 'consumed' if cod else 'reserved', 'createdAt': now,
                    **({'consumedAt': now} if cod else {'expiresAt': now + timedelta(minutes=30)})}, session=transaction)
        pricing = value['pricing']
        old_lines = {item['variantId']: item['orderLineId'] for item in (original or {}).get('items',[])}
        items = [{**item, 'orderLineId': old_lines.get(item['variantId']) or str(ObjectId())} for item in value['items']]
        status = 'confirmed' if cod else 'pending_payment'
        event = {'field': 'status', 'from': None, 'to': status, 'actor_type': 'operator', 'actor_id': actor_id,
            'reason': 'Owner order created from reviewed server quote', 'at': now.isoformat()}
        row = {'_id': oid, 'tenant_id': tenant_id, 'source': 'operator', 'createdBy': actor_id,
            'user_id': value['customerId'], 'customer_id': value['customerId'],
            'orderNumber': f'ORD-{order_id[-8:].upper()}', 'order_number': f'ORD-{order_id[-8:].upper()}',
            **{k: v for k, v in value.items() if k not in {'customerId','customerVersion','items'}},
            'items': items, 'currency': pricing['currency'], 'status': status, 'paymentStatus': 'pending',
            'fulfillmentStatus': 'unfulfilled', 'statusHistory': [event], 'sourceQuoteId': quote['_id'],
            'idempotencyKey': key, 'operatorCreateReceipt': {'actorId': actor_id, 'hash': request_hash},
            'inventory_reserved': bool(reservation_ids) and not cod, 'inventory_consumed': bool(reservation_ids) and cod,
            'inventoryReservationIds': reservation_ids, 'fulfillmentAllocatedQuantities': {i['orderLineId']: 0 for i in items},
            'paid_minor': 0, 'refunded_minor': 0, 'balance_minor': pricing['totalMinor'],
            'total': pricing['total'], 'totalAmount': pricing['total'], 'subtotal': pricing['subtotal'],
            'createdAt': now, 'updatedAt': now}
        for field in ('subtotal','discount','shipping','tax','total'): row[field+'_minor'] = pricing[field+'Minor']
        if original:
            prior = {key: original.get(key) for key in ('items','pricing','currency','customer_id','user_id','email','customerName','customerGstin','shippingAddress','billingAddress','shippingAddressId','billingAddressId','fulfillmentMethod','pickupLocation','pickupContact','notes','inventoryReservationIds')}
            await db['commerce_order_revisions'].insert_one({'tenantId':tenant_id,'orderId':order_id,'actorId':actor_id,'at':now,'prior':prior,'sourceQuoteId':quote['_id']},session=transaction)
            preserved = {'_id','createdAt','createdBy','status','paymentStatus','fulfillmentStatus','statusHistory','operatorCreateReceipt','idempotencyKey','paid_minor','refunded_minor'}
            changes = {key:value for key,value in row.items() if key not in preserved}
            event = {'field':'order','from':digest(prior),'to':quote['checksum'],'actor_type':'operator','actor_id':actor_id,'reason':'Quoted items and addresses updated before payment and fulfillment','at':now.isoformat()}
            await db['commerce_orders'].update_one({'_id':oid,'tenant_id':tenant_id},{'$set':changes,'$push':{'statusHistory':event}},session=transaction)
            row = {**original,**changes,'statusHistory':[*original.get('statusHistory',[]),event]}
        else:
            await db['commerce_orders'].insert_one(row, session=transaction)
        await db['commerce_operator_receipts'].insert_one({'_id':receipt_id,'tenantId':tenant_id,'actorId':actor_id,'hash':request_hash,'orderId':order_id,'at':now},session=transaction)
        await db['commerce_checkout_quotes'].update_one({'_id': quote['_id'], 'status': 'active'},
            {'$set': {'status': 'converted', 'orderId': order_id, 'convertedAt': now}}, session=transaction)
        await db['audit_events'].insert_one({'action': 'commerce.order.updated' if original else 'commerce.order.created', 'tenantId': tenant_id,
            'orderId': order_id, 'actorId': actor_id, 'customerId': value['customerId'], 'at': now}, session=transaction)
        return public_order(row)
    async with await db.client.start_session() as transaction:
        return await transaction.with_transaction(commit)


async def edit_notes(db, tenant_id, actor_id, identity, payload, key):
    row = await order_or_404(db, tenant_id, identity)
    receipt = row.get('lastOperatorEdit') or {}
    request_hash = digest(payload)
    if receipt.get('key') == key and receipt.get('actorId') == str(actor_id):
        if receipt.get('hash') != request_hash: raise HTTPException(409, 'This save key belongs to different notes.')
        return public_order(row)
    if digest(row) != payload['version']: raise HTTPException(409, 'Order changed. Reload it before editing notes.')
    now = datetime.now(UTC)
    changes = {'notes': payload['notes'], 'updatedAt': now, 'lastOperatorEdit':
        {'key': key, 'hash': request_hash, 'actorId': str(actor_id), 'at': now}}
    query = {'_id': row['_id'], 'tenant_id': str(tenant_id)}
    for field in ('notes','updatedAt','lastOperatorEdit'):
        query[field] = row[field] if field in row else {'$exists': False}
    event = {'field': 'notes', 'from': row.get('notes'), 'to': payload['notes'], 'actor_type': 'operator',
        'actor_id': str(actor_id), 'reason': 'Order notes edited', 'at': now.isoformat()}
    result = await db['commerce_orders'].update_one(query, {'$set': changes, '$push': {'statusHistory': event}})
    if result.matched_count != 1: raise HTTPException(409, 'Order changed while saving. Reload before retrying.')
    return public_order(await order_or_404(db, tenant_id, identity))
