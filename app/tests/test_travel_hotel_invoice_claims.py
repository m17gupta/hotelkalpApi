import asyncio
import pytest
from fastapi import HTTPException
from app.services.kalp_hotel.composite_invoices import check_claims


@pytest.mark.parametrize('invoice_id', ['room-1', 'group-stay'])
def test_travel_room_charge_blocks_single_and_consolidated_hotel_invoice(invoice_id):
    class Collection:
        async def find_one(self, query):
            assert query['bookingIds'] == {'$in': ['room-1']}
            assert len(query['$or']) == 2
            return {'_id': 'stay', 'travelBookingId': 'trip', 'bookingIds': ['room-1']}
    class Database:
        def __getitem__(self, name):
            assert name == 'hotel_reservation_groups', 'Reject before other billing reads or writes'
            return Collection()
    with pytest.raises(HTTPException) as error:
        asyncio.run(check_claims(Database(), ['room-1'], invoice_id))
    assert error.value.status_code == 409
    assert 'Travel booking' in error.value.detail


@pytest.mark.parametrize('claimed', [False, True])
def test_standalone_hotel_keeps_existing_claim_rules(claimed):
    class Collection:
        def __init__(self, name): self.name = name
        async def find_one(self, query):
            if self.name == 'hotel_reservation_groups': return None
            if self.name == 'hotel_invoice_claims' and claimed: return {'invoiceId': 'other'}
            return None
    class Database:
        def __getitem__(self, name): return Collection(name)
    if claimed:
        with pytest.raises(HTTPException) as error:
            asyncio.run(check_claims(Database(), ['room-1'], 'room-1'))
        assert error.value.status_code == 409
    else:
        asyncio.run(check_claims(Database(), ['room-1'], 'room-1'))
