"""Deployment checks never trade atomic financial writes for standalone fallback."""
import asyncio
from contextlib import asynccontextmanager, ExitStack
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
from pymongo.errors import OperationFailure

from app.services.kalp_hotel import transaction_support as support
from app.services.kalp_hotel import booking_advances as booking, source_advances as source
from app.services.kalp_hotel import composite_invoices as composite, invoices, reservation_groups as groups
from app.api.routes.kalp_hotel import mobile_operations as routes
from app.api.routes.kalp_hotel import mobile_editors

REPLICA = {'ok': 1, 'setName': 'fixture', 'isWritablePrimary': True, 'maxWireVersion': 25, 'logicalSessionTimeoutMinutes': 30}
STANDALONE = {key: value for key, value in REPLICA.items() if key != 'setName'}

class Admin:
    def __init__(self, hello=STANDALONE, fcv=None, error=None):
        self.hello, self.fcv, self.error, self.calls = hello, fcv or {'version': '8.0'}, error, []
    async def command(self, command, **kwargs):
        self.calls.append(command)
        if self.error: raise self.error
        return deepcopy(self.hello if command == 'hello' else {'ok': 1, 'featureCompatibilityVersion': self.fcv})

class Database:
    def __init__(self, admin=None):
        self.raw = AsyncMongoMockClient()['fixture_transactions']
        self.name = 'fixture_transactions'
        self.client = SimpleNamespace(admin=admin or Admin())
    def __getitem__(self, name): return self.raw[name]

@pytest.mark.parametrize('hello,status', [
    (STANDALONE, 'unsupported'),
    (REPLICA, 'supported'),
    ({**REPLICA, 'logicalSessionTimeoutMinutes': None}, 'unsupported'),
    ({**REPLICA, 'maxWireVersion': 6}, 'unsupported'),
    ({**REPLICA, 'maxWireVersion': None}, 'unknown'),
    ({**REPLICA, 'readOnly': True}, 'unsupported'),
    ({**REPLICA, 'isWritablePrimary': False}, 'unknown'),
    ({'ok': 1, 'msg': 'isdbgrid', 'maxWireVersion': 8, 'logicalSessionTimeoutMinutes': 30}, 'supported'),
    ({'ok': 1, 'msg': 'isdbgrid', 'maxWireVersion': 7, 'logicalSessionTimeoutMinutes': 30}, 'unsupported'),
    ({}, 'unknown'),
    ({'ok': 1}, 'unknown'),
])
def test_topology_does_not_confuse_sessions_with_transactions(hello, status):
    assert support.topology_support(hello)['status'] == status

@pytest.mark.parametrize('fcv,status', [
    ({'version': '3.6'}, 'unsupported'),
    ({'version': '4.0'}, 'supported'),
    ({'version': '8.0', 'targetVersion': '7.0'}, 'unknown'),
    ({'version': 'invalid'}, 'unknown'),
])
def test_fcv_is_checked_without_writes(fcv, status):
    admin = Admin(REPLICA, fcv)
    result = asyncio.run(support.transaction_support(Database(admin)))
    assert result['status'] == status
    assert admin.calls == ['hello', {'getParameter': 1, 'featureCompatibilityVersion': 1}]


def test_metadata_error_is_unknown_and_does_not_expose_driver_details():
    admin = Admin(error=OperationFailure('private host and credential detail', code=13))
    result = asyncio.run(support.transaction_support(Database(admin)))
    assert result['status'] == 'unknown' and not result['supported']
    assert 'private' not in result['reason'] and 'credential' not in result['reason']


def test_sharded_compatibility_version_requires_42():
    admin = Admin({'ok': 1, 'msg': 'isdbgrid', 'maxWireVersion': 8, 'logicalSessionTimeoutMinutes': 30}, {'version': '4.0'})
    assert asyncio.run(support.transaction_support(Database(admin)))['status'] == 'unsupported'


def test_permission_to_read_hello_does_not_substitute_for_fcv_metadata():
    class PartialAdmin(Admin):
        async def command(self, command, **kwargs):
            if command != 'hello': raise OperationFailure('not authorized', code=13)
            return REPLICA
    assert asyncio.run(support.transaction_support(Database(PartialAdmin())))['status'] == 'unknown'


def draft(identity='booking', kind='booking'):
    return {'_id': identity, 'id': identity, 'bookingId': identity, 'sourceType': kind, 'status': 'draft', 'sourceHash': 'hash', 'revision': 0,
            'data': {'currency': {'code': 'INR'}, 'invoice': {'totals': {'total_payable': 10}}}}

PAYLOAD = {'requestKey': 'fixture-key', 'expectedRevision': 0, 'sourceHash': 'hash', 'currency': 'INR', 'amountMinor': 1000,
           'method': 'cash', 'reference': 'fixture-reference', 'note': 'fixture', 'received': True}

@pytest.mark.parametrize('unknown', [False, True])
@pytest.mark.parametrize('operation', ['group_receipt', 'composite_draft',
    'group_draft', 'manual_draft', 'group_save', 'source_issue', 'composite_issue', 'booking_draft', 'booking_issue', 'mobile_booking_issue'])
def test_unsupported_or_unknown_blocks_before_any_write_or_number_reservation(operation, unknown):
    async def scenario():
        admin = Admin(error=OperationFailure('fixture unavailable', code=13)) if unknown else Admin()
        db = Database(admin)
        await db['hotel_invoices'].insert_one(draft())
        await db['hotel_invoices'].insert_one(draft('group-fixture', 'group'))
        await db['hotel_booking_advances'].insert_one({'_id': 'booking', 'events': []})
        collections = ['hotel_invoices','hotel_booking_advances','hotel_source_advances','hotel_invoice_claims',
                       'hotel_reservation_groups','bookings','hotel_invoice_numbers','hotel_invoice_counters','audit_events']
        async def snapshot(): return {name: await db[name].find({}).to_list(length=None) for name in collections}
        before = await snapshot()
        @asynccontextmanager
        async def forbidden_lock(*args, **kwargs):
            raise AssertionError('Unsupported operation entered the write lock')
            yield
        async def read_invoice(name, identity): return await db['hotel_invoices'].find_one({'_id': identity})
        group_payload = SimpleNamespace(model_dump=lambda **kw: {'fixture': True}, request_key='fixture')
        with ExitStack() as patches:
            for module in (booking, source, composite, invoices, groups):
                patches.enter_context(patch.object(module, 'database', return_value=db))
                patches.enter_context(patch.object(module, 'inventory_lock', forbidden_lock))
            patches.enter_context(patch.object(invoices, 'read', read_invoice))
            patches.enter_context(patch.object(routes.service, 'database', return_value=db))
            if operation.endswith('_receipt'): action = source.record(db.name, operation.removesuffix('_receipt'), 'fixture', PAYLOAD, 'actor')
            elif operation == 'composite_draft': action = composite.save_draft(db.name, draft('new-group', 'group'), 'actor', 0)
            elif operation == 'group_draft': action = composite.group_draft(db.name, 'fixture', 'actor')
            elif operation == 'manual_draft': action = composite.manual_draft(db.name, None, 'actor')
            elif operation == 'group_save': action = groups.save(db.name, group_payload, 'actor', 'new-group')
            elif operation == 'source_issue': action = source.issue(db.name, 'group', 'fixture', 'hash', 'actor')
            elif operation == 'composite_issue': action = composite.issue(db.name, 'group-fixture', 'hash', 'actor')
            elif operation == 'booking_draft': action = invoices.draft(db.name, 'booking', 'actor', refresh=True)
            elif operation == 'booking_issue': action = invoices.finalize(db.name, 'booking', 'hash', 'actor')
            else:
                patches.enter_context(patch.object(booking, 'read', AsyncMock(return_value={'invoiceIssued': False, 'canIssue': True, 'sourceHash': 'hash'})))
                action = routes.issue_invoice('booking', {'sourceHash': 'hash'}, SimpleNamespace(tenant_db_name=db.name, user_id='actor'))
            with pytest.raises(HTTPException) as error: await action
            assert error.value.status_code == 503
        assert before == await snapshot()
        assert admin.calls == ['hello']
    asyncio.run(scenario())


def test_receipt_replay_and_issued_invoice_replay_remain_readable_without_support():
    async def scenario():
        db = Database()
        event = {'requestKey': PAYLOAD['requestKey'], 'requestFingerprint': booking.fingerprint(PAYLOAD)}
        await db['hotel_booking_advances'].insert_one({'_id': 'booking', 'events': [event]})
        await db['hotel_source_advances'].insert_one({'_id': 'order-kitchen-order', 'events': [event]})
        issued = draft('group-fixture', 'group') | {'status': 'issued'}
        await db['hotel_invoices'].insert_one(issued)
        with patch.object(booking, 'database', return_value=db), patch.object(booking, 'read', AsyncMock(return_value={'historical': True})):
            assert await booking.record(db.name, 'booking', PAYLOAD, 'actor') == {'historical': True}
        with patch.object(source, 'database', return_value=db), patch.object(source, 'read', AsyncMock(return_value={'historical': True})):
            assert await source.record(db.name, 'kitchen', 'order', PAYLOAD, 'actor') == {'historical': True}
            assert (await source.issue(db.name, 'group', 'fixture', 'hash', 'actor'))['status'] == 'issued'
        with patch.object(composite, 'database', return_value=db):
            assert (await composite.issue(db.name, 'group-fixture', 'hash', 'actor'))['status'] == 'issued'
        assert db.client.admin.calls == []
        assert len((await db['hotel_booking_advances'].find_one({'_id': 'booking'}))['events']) == 1
    asyncio.run(scenario())


def test_booking_payment_read_preserves_evidence_and_disables_actions():
    async def scenario():
        db = Database()
        await db['hotel_booking_advances'].insert_one({'_id': 'booking', 'revision': 1, 'events': [{'id':'event', 'amountMinor':1000, 'currency':'INR'}]})
        stay = SimpleNamespace(currency='INR',grand_total=10,is_enquiry=False,status='confirmed',model_dump=lambda **kw: {})
        with patch.object(booking,'database',return_value=db), patch.object(booking,'booking',AsyncMock(return_value=stay)), patch.object(invoices,'snapshot',AsyncMock(return_value=draft())):
            result = await booking.read(db.name, 'booking')
        assert result['receivedMinor'] == 1000 and len(result['events']) == 1
        assert result['invoiceReady'] and not result['canRecord'] and not result['canIssue']
        assert result['transactionSupport']['status'] == 'unsupported'
    asyncio.run(scenario())


@pytest.mark.parametrize('kind', ['group'])
def test_receipt_blocks_if_capability_changes_after_preflight(kind):
    async def scenario():
        db = Database(Admin(REPLICA))
        @asynccontextmanager
        async def lock(*args, **kwargs): yield
        current = {'transactionSupport': support.result('unsupported', support.UNSUPPORTED)}
        module = booking if kind == 'booking' else source
        with patch.object(module, 'database', return_value=db), patch.object(module, 'inventory_lock', lock), patch.object(module, 'read', AsyncMock(return_value=current)):
            with pytest.raises(HTTPException) as error:
                if kind == 'booking': await booking.record(db.name, 'fixture', PAYLOAD, 'actor')
                else: await source.record(db.name, kind, 'fixture', PAYLOAD, 'actor')
        assert error.value.status_code == 503
        assert not await db['hotel_booking_advances'].count_documents({})
        assert not await db['hotel_source_advances'].count_documents({})
        assert not await db['hotel_invoice_claims'].count_documents({})
    asyncio.run(scenario())


def test_shared_group_registration_guard_runs_before_lock_or_revision_write():
    async def scenario():
        db = Database()
        @asynccontextmanager
        async def forbidden_lock(*args, **kwargs):
            raise AssertionError('Group registration acquired a write lock')
            yield
        with patch.object(mobile_editors, 'database', return_value=db), patch.object(mobile_editors, 'inventory_lock', forbidden_lock), patch.object(mobile_editors.bookings, 'get_by_id', AsyncMock(return_value=SimpleNamespace(group_id='group'))):
            with pytest.raises(HTTPException) as error:
                await mobile_editors.assign_registration('child', None, SimpleNamespace(tenant_db_name=db.name))
        assert error.value.status_code == 503
        assert not await db['bookings'].count_documents({})
        assert not await db['hotel_reservation_groups'].count_documents({})
    asyncio.run(scenario())


def test_single_booking_registration_keeps_its_nontransactional_path():
    async def scenario():
        db = Database()
        @asynccontextmanager
        async def lock(*args, **kwargs): yield
        stay = SimpleNamespace(group_id=None, status='confirmed', adults=1, children=0, model_dump=lambda: {})
        save = AsyncMock()
        with patch.object(mobile_editors, 'database', return_value=db), patch.object(mobile_editors, 'inventory_lock', lock), patch.object(mobile_editors.bookings, 'get_by_id', AsyncMock(return_value=stay)), patch.object(mobile_editors.bookings, 'update', save), patch.object(mobile_editors, 'digest', return_value='hash'), patch.object(mobile_editors, 'registration', AsyncMock(return_value={'pending': True})):
            result = await mobile_editors.assign_registration('booking', SimpleNamespace(sourceHash='hash', leadId=None, companions=[]), SimpleNamespace(tenant_db_name=db.name))
        assert result == {'pending': True} and save.await_count == 1
        assert db.client.admin.calls == []
    asyncio.run(scenario())
