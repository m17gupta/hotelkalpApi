"""Reminder previews use canonical order recipients and never send messages."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.services.kalp_hotel import source_advances as service


def order(target='dine_in', customer=None, linked=False, kind='kitchen'):
    row = {'status': 'done', 'target': target, 'reference': 'DEMO-ORDER-1', 'guest': 'Dining guest',
           'customer': customer or {}, 'currency': 'INR', 'room': '101' if linked else '',
           'tableName': 'D01', 'areaName': 'Dining',
           'lines': [{'kind': kind, 'name': 'Tea' if kind == 'kitchen' else 'Laundry', 'unit': 'item', 'quantity': 1, 'rateMinor': 8000}]}
    if linked: row['bookingId'] = 'stay-one'
    return row


def balance(**changes):
    return {'invoiceIssued': False, 'invoiceReady': True, 'sourceHash': 'current-quote',
            'currency': 'INR', 'balanceMinor': 6000} | changes


async def compiled(*args, **kwargs):
    # Keep the real order_snapshot payer decision; only the unrelated template
    # compilation is replaced. The production compiler writes this same client.
    return {'sourceHash': 'current-quote', 'data': {'invoice': {'client': deepcopy(args[3])}}}


@pytest.mark.parametrize('target', ['dine_in', 'table', 'takeaway', 'delivery'])
def test_unlinked_restaurant_preview_uses_own_recipient_without_stay_lookup(target):
    row = order(target, {'name': 'Restaurant company', 'email': 'dining@example.invalid'})
    original = deepcopy(row)
    stay = AsyncMock(side_effect=AssertionError('An unlinked order has no stay to read'))
    bill_to = AsyncMock(side_effect=AssertionError('Dining payer must not come from a stay'))
    with patch.object(service, 'source', new=AsyncMock(return_value=row)), patch.object(service, 'read', new=AsyncMock(return_value=balance())), \
            patch.object(service, 'booking', new=stay), patch.object(service, 'bill_to', new=bill_to), \
            patch('app.services.kalp_hotel.composite_invoices.compiled_snapshot', new=compiled):
        result = asyncio.run(service.reminder('business-one', 'kitchen', 'order-one'))
    assert result['email'] == 'dining@example.invalid' and result['sent'] is False
    assert 'Hello Restaurant company,' in result['text'] and 'INR 60.00' in result['text']
    stay.assert_not_awaited(); bill_to.assert_not_awaited()
    assert row == original


@pytest.mark.parametrize('target', ['table', 'dine_in'])
@pytest.mark.parametrize('customer', [{'name': 'Explicit diner', 'email': 'diner@example.invalid'}, {}])
def test_linked_dining_preview_never_inherits_stay_company_or_contact(target, customer):
    row = order(target, customer, linked=True)
    stay = SimpleNamespace(is_test=False, guest_name='Stay guest', guest_email='stay@example.invalid')
    forbidden = AsyncMock(side_effect=AssertionError('Stay company must not be used for this restaurant bill'))
    with patch.object(service, 'source', new=AsyncMock(return_value=row)), patch.object(service, 'read', new=AsyncMock(return_value=balance())), \
            patch.object(service, 'booking', new=AsyncMock(return_value=stay)), patch.object(service, 'bill_to', new=forbidden), \
            patch('app.services.kalp_hotel.composite_invoices.compiled_snapshot', new=compiled):
        result = asyncio.run(service.reminder('business-one', 'kitchen', 'order-one'))
    assert result['email'] == customer.get('email', '') and result['sent'] is False
    assert 'Hello ' + customer.get('name', 'Dining guest') + ',' in result['text']
    assert 'stay@example.invalid' not in str(result)
    forbidden.assert_not_awaited()


def test_room_service_preview_retains_canonical_explicit_company_recipient():
    row = order('room', linked=True, kind='service')
    stay = SimpleNamespace(is_test=False, guest_name='Stay guest', guest_email='stay@example.invalid', guest_phone='')
    recipient = {'kind': 'company', 'companySnapshot': {'name': 'Stay company', 'country': 'IN', 'email': 'company@example.invalid'}}
    with patch.object(service, 'source', new=AsyncMock(return_value=row)), patch.object(service, 'read', new=AsyncMock(return_value=balance())), \
            patch.object(service, 'booking', new=AsyncMock(return_value=stay)), patch.object(service, 'bill_to', new=AsyncMock(return_value=recipient)), \
            patch('app.services.kalp_hotel.composite_invoices.compiled_snapshot', new=compiled):
        result = asyncio.run(service.reminder('business-one', 'service', 'order-one'))
    assert result['email'] == 'company@example.invalid' and 'Hello Stay company,' in result['text']
    assert result['sent'] is False


@pytest.mark.parametrize('changes', [{'invoiceIssued': True}, {'invoiceReady': False}])
def test_existing_issued_and_tax_review_guards_do_not_build_or_send_preview(changes):
    snapshot = AsyncMock(side_effect=AssertionError('Rejected preview must not compile a new quote'))
    with patch.object(service, 'source', new=AsyncMock(return_value=order())), patch.object(service, 'read', new=AsyncMock(return_value=balance(**changes))), patch.object(service, 'snapshot', new=snapshot):
        with pytest.raises(HTTPException) as error: asyncio.run(service.reminder('business-one', 'kitchen', 'order-one'))
    assert error.value.status_code == 409
    snapshot.assert_not_awaited()


def test_changed_recipient_or_quote_requires_fresh_preview():
    changed = {'sourceHash': 'new-recipient-quote', 'data': {'invoice': {'client': {'name': 'Changed', 'email': 'new@example.invalid'}}}}
    with patch.object(service, 'source', new=AsyncMock(return_value=order())), patch.object(service, 'read', new=AsyncMock(return_value=balance())), patch.object(service, 'snapshot', new=AsyncMock(return_value=changed)):
        with pytest.raises(HTTPException) as error: asyncio.run(service.reminder('business-one', 'kitchen', 'order-one'))
    assert error.value.status_code == 409 and 'recipient changed' in error.value.detail


def test_foreign_source_rejection_is_preserved_before_balance_or_recipient_lookup():
    read = AsyncMock(side_effect=AssertionError('Foreign source has no balance access'))
    with patch.object(service, 'source', new=AsyncMock(side_effect=HTTPException(404, 'Billing source not found in this business.'))), patch.object(service, 'read', new=read):
        with pytest.raises(HTTPException) as error: asyncio.run(service.reminder('other-business', 'kitchen', 'order-one'))
    assert error.value.status_code == 404
    read.assert_not_awaited()


def test_group_preview_keeps_existing_recipient_contract():
    row = {'reference': 'GROUP-1', 'payer': {'name': 'Group guest', 'email': 'group@example.invalid'}}
    with patch.object(service, 'source', new=AsyncMock(return_value=row)), patch.object(service, 'read', new=AsyncMock(return_value=balance())), patch.object(service, 'snapshot', new=AsyncMock(side_effect=AssertionError('Group preview unchanged'))):
        result = asyncio.run(service.reminder('business-one', 'group', 'group-one'))
    assert result['email'] == 'group@example.invalid' and 'Hello Group guest,' in result['text'] and result['sent'] is False
