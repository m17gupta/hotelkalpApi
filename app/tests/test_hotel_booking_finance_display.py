from copy import deepcopy
import asyncio
from unittest.mock import AsyncMock, patch

from app.services.kalp_hotel.booking_finance_display import project


def charge(kind='booking', source='booking-one', **extra):
    return {'kind': kind, 'sourceId': source, 'currency': 'INR',
            'invoiceId': None, 'invoiceIssued': False, 'invoiceReady': False,
            'chargeMinor': 10000, 'receivedMinor': 0, 'balanceMinor': 10000,
            'status': 'unpaid', 'events': [], **extra}


def test_recorded_modes_ignore_simulations_refunds_and_do_not_reveal_receipt_details():
    events = [{'amountMinor': 1000, 'method': 'cash', 'reference': 'private-ref', 'proofId': 'private-proof'},
              {'kind': 'receipt', 'mode': 'recorded', 'amountMinor': 2000, 'method': 'other', 'paymentMethod': 'upi'},
              {'kind': 'refund', 'mode': 'recorded', 'amountMinor': 100, 'method': 'bank'},
              {'kind': 'receipt', 'mode': 'simulation', 'amountMinor': 100, 'method': 'card'}]
    state = {'currency': 'INR', 'charges': [charge(events=events), charge('kitchen', 'food', events=events)]}
    before = deepcopy(state)
    result = project(state)
    assert result['paymentMethods'] == ['cash', 'upi']
    assert not result['hasUnknownPaymentMethod']
    assert 'private' not in str(result)
    assert state == before


def test_restaurant_is_separate_from_room_group_and_service_charges():
    state = {'currency': 'INR', 'charges': [charge('group'), charge('service', 'laundry'),
        charge('kitchen', 'food-one', receivedMinor=2000, balanceMinor=8000),
        charge('kitchen', 'food-two', invoiceId='food-invoice', invoiceIssued=True, invoiceReady=True)]}
    result = project(state)['restaurant']
    assert result['orderCount'] == 2 and result['invoiceCount'] == 1
    assert result['chargeMinor'] == 20000 and result['receivedMinor'] == 2000 and result['balanceMinor'] == 18000
    assert result['items'][0]['invoiceIssued'] is False
    assert result['items'][1]['invoiceId'] == 'food-invoice'


def test_unpaid_has_no_invented_method_and_no_restaurant_orders_is_known_zero():
    result = project({'currency': 'INR', 'charges': [charge()]})
    assert result['paymentMethods'] == [] and not result['hasUnknownPaymentMethod']
    assert result['restaurant']['orderCount'] == 0 and result['restaurant']['balanceMinor'] == 0
    unknown = project({'currency': 'INR', 'charges': [charge(events=[{'amountMinor': 100, 'method': 'not-known'}])]})
    assert unknown['hasUnknownPaymentMethod'] and unknown['paymentMethods'] == []


def test_missing_or_inconsistent_liabilities_are_unavailable_not_zero():
    assert project({})['available'] is False
    for invalid in (charge('kitchen', 'food', status='unrecorded'),
                    charge('kitchen', 'food', currency='USD'),
                    charge('kitchen', 'food', balanceMinor=True),
                    charge('kitchen', 'food', mode='simulation')):
        assert project({'currency': 'INR', 'charges': [invalid]})['restaurant'] == {'available': False}
    duplicate = charge('kitchen', 'food', invoiceId='same')
    assert project({'currency': 'INR', 'charges': [duplicate, duplicate]})['restaurant'] == {'available': False}


def test_page_finance_projection_is_opt_in_and_read_only():
    from app.services.kalp_hotel import mobile_operations, payment_policy, reservation_status
    from mongomock_motor import AsyncMongoMockClient
    db = AsyncMongoMockClient()['projection-fixture']
    raw = {'id': 'booking-one', 'guestName': 'Synthetic Guest', 'guestEmail': 'guest@example.invalid',
        'guestPhone': '0000000000', 'roomTypeId': 'type', 'roomTypeName': 'Fixture',
        'roomNumber': '101', 'checkIn': '2026-12-01', 'checkOut': '2026-12-02', 'nights': 1,
        'adults': 1, 'children': 0, 'currency': 'INR', 'totalRoomCost': 100, 'totalMealCost': 0,
        'grandTotal': 100, 'status': 'confirmed'}
    state = {'currency': 'INR', 'status': 'unpaid', 'chargeMinor': 10000, 'receivedMinor': 0,
             'balanceMinor': 10000, 'canCheckout': False, 'charges': [charge(), charge('kitchen', 'food')]}
    async def identity(name, rows): return rows
    with patch.object(mobile_operations, 'database', return_value=db), \
         patch.object(mobile_operations, 'booking_query', new=AsyncMock(return_value={})), \
         patch.object(mobile_operations, 'page', new=AsyncMock(side_effect=lambda *a: {'items': [deepcopy(raw)], 'total': 1})), \
         patch.object(reservation_status, 'booking_rows', new=identity), \
         patch.object(payment_policy, 'read', new=AsyncMock(return_value=state)) as reader:
        hidden = asyncio.run(mobile_operations.booking_page('projection-fixture', finance=False))
        assert 'bookingFinanceDisplay' not in hidden['items'][0]
        reader.assert_not_awaited()
        visible = asyncio.run(mobile_operations.booking_page('projection-fixture', finance=True))
        assert visible['items'][0]['bookingFinanceDisplay']['restaurant']['balanceMinor'] == 10000
        assert visible['items'][0]['paymentSummary']['balanceMinor'] == state['balanceMinor']
    assert asyncio.run(db['hotel_finance_events'].count_documents({})) == 0
