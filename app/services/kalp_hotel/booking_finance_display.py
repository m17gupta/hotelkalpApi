"""Small, read-only list projection of already authorized canonical liabilities.

Never changes invoice selection, payer, payment status or checkout permission.
Receipt references, evidence, collector identity and guest data are not exposed.
"""
from pydantic import ValidationError
from app.schemas.kalp_hotel.booking_finance_display import BookingFinanceDisplay

VERSION = 'hotel.booking-finance-display.v1'
METHODS = {'cash', 'bank_transfer', 'card', 'upi', 'other'}


def unavailable():
    return {'contractVersion': VERSION, 'available': False}


def project(state):
    charges = state.get('charges')
    if not isinstance(charges, list):
        return unavailable()
    methods, unknown_method = set(), False
    for charge in charges:
        events = charge.get('events')
        if not isinstance(events, list):
            unknown_method = True
            continue
        for event in events:
            if event.get('kind', 'receipt') != 'receipt' or event.get('mode', 'recorded') != 'recorded':
                continue
            amount = event.get('amountMinor')
            if type(amount) is not int or amount <= 0:
                unknown_method = True
                continue
            method = event.get('paymentMethod') or event.get('method')
            if method == 'bank':
                method = 'bank_transfer'
            if method in METHODS:
                methods.add(method)
            else:
                unknown_method = True

    restaurant = [charge for charge in charges if charge.get('kind') == 'kitchen']
    rows, identities = [], set()
    known = True
    for charge in restaurant:
        source = charge.get('sourceId')
        identity = charge.get('invoiceId') or source
        if not isinstance(source, str) or not source or identity in identities:
            known = False
            break
        identities.add(identity)
        money = {key: charge.get(key) for key in ('chargeMinor', 'receivedMinor', 'balanceMinor')}
        if (any(type(value) is not int or value < 0 for value in money.values())
                or charge.get('currency') != state.get('currency')
                or charge.get('status') in {'unavailable', 'unrecorded'}
                or charge.get('mode') == 'simulation'):
            known = False
            break
        rows.append({'sourceId': source, 'invoiceId': charge.get('invoiceId'),
                     'invoiceIssued': charge.get('invoiceIssued') is True,
                     'invoiceReady': charge.get('invoiceReady') is True, **money})
    summary = {'available': False}
    if known:
        summary = {'available': True, 'currency': state.get('currency'),
                   'orderCount': len(rows), 'invoiceCount': sum(row['invoiceIssued'] for row in rows),
                   'chargeMinor': sum(row['chargeMinor'] for row in rows),
                   'receivedMinor': sum(row['receivedMinor'] for row in rows),
                   'balanceMinor': sum(row['balanceMinor'] for row in rows),
                   'items': rows, 'basis': 'separate_restaurant_liabilities'}
    result = {'contractVersion': VERSION, 'available': True,
              'paymentMethods': sorted(methods), 'hasUnknownPaymentMethod': unknown_method,
              'paymentMethodBasis': 'recorded_receipts', 'restaurant': summary}
    try:
        return BookingFinanceDisplay.model_validate(result).model_dump(mode='json')
    except ValidationError:
        return unavailable()
