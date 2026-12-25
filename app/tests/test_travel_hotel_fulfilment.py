import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.services import travel_hotel_fulfilment as service


@pytest.mark.parametrize('case', ['expired', 'plan_changed', 'booking_changed', 'wrong_hash'])
def test_reservation_rejects_stale_or_unreviewed_quote_before_inventory(monkeypatch, case):
    plan = {'revision': 2, 'status': 'planned', 'property_id': 'p1'}
    booking = {'revision': 1}
    quoted = {'review_hash': 'a'*64, 'plan_revision': 2, 'booking_revision': 1,
              'expiresAt': (datetime.now(UTC)+timedelta(minutes=10)).isoformat()}
    if case == 'expired': quoted['expiresAt'] = (datetime.now(UTC)-timedelta(seconds=1)).isoformat()
    if case == 'plan_changed': plan['revision'] = 3
    if case == 'booking_changed': booking['revision'] = 2
    if case == 'wrong_hash': quoted['review_hash'] = 'b'*64
    class Quotes:
        async def find_one(self, query):
            assert query == {'_id': 'quote', 'booking_id': 'booking', 'plan_id': 'plan', 'property_id': 'p1'}
            return quoted
    async def load(*args): return {'travel_hotel_reservation_quotes': Quotes()}, booking, plan
    monkeypatch.setattr(service, 'load_plan', load)
    @asynccontextmanager
    async def lock(*args): yield
    monkeypatch.setattr(service, 'inventory_lock', lock)
    async def no_inventory(*args): raise AssertionError('Stale quote reached inventory')
    monkeypatch.setattr(service, 'reservation_input', no_inventory)
    with pytest.raises(HTTPException) as error:
        asyncio.run(service.reserve('booking', 'plan', service.Reserve(expected_revision=2, quote_id='quote', review_hash='a'*64), SimpleNamespace(tenant_db_name='owned'), None))
    assert error.value.status_code == 409
