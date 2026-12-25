import asyncio
from types import SimpleNamespace
import pytest
from pydantic import ValidationError
from fastapi import HTTPException
from app.api.routes.travel_catalog import Listing, HotelBinding, listing_storage, validate_hotel_binding


def test_binding_modes_do_not_imply_partner_inventory():
    for data in ({'mode': 'partner'},
                 {'mode': 'catalogue_only', 'property_id': 'default'},
                 {'mode': 'partner', 'supplier_label': 'Supplier', 'property_id': 'default'}):
        with pytest.raises(ValidationError):
            HotelBinding(**data)
    assert HotelBinding(mode='catalogue_only').property_id is None
    assert HotelBinding(mode='operated').property_id is None
    assert HotelBinding(mode='partner', supplier_label='Supplier').property_id is None


def test_legacy_listing_edits_preserve_unmentioned_binding():
    update = listing_storage('hotels', Listing(name='Edited hotel'))
    assert 'hotel_binding' not in update
    assert update['hotelName'] == 'Edited hotel'


def test_operated_binding_requires_business_permission_and_owned_database():
    payload = Listing(name='Hotel', hotel_binding={'mode': 'operated', 'property_id': 'foreign'})
    session = SimpleNamespace(permissions=[], tenant_db_name='owned-business',tenant_id='own')
    with pytest.raises(HTTPException) as denied:
        asyncio.run(validate_hotel_binding('hotels', payload, session, None))
    assert denied.value.status_code == 403
    session.permissions = ['hotel.properties.manage']
    control=SimpleNamespace(get=lambda *args:SimpleNamespace(mongo_db_name='another-business',vertical_packs=['hotel']))
    with pytest.raises(HTTPException) as missing:
        asyncio.run(validate_hotel_binding('hotels', payload, session, control))
    assert missing.value.status_code == 403
    control=SimpleNamespace(get=lambda *args:SimpleNamespace(mongo_db_name='owned-business',vertical_packs=['hotel']))
    asyncio.run(validate_hotel_binding('hotels',Listing(name='Hotel',hotel_binding={'mode':'operated'}),session,control))
    with pytest.raises(HTTPException) as wrong_resource:
        asyncio.run(validate_hotel_binding('activities', payload, session, None))
    assert wrong_resource.value.status_code == 422
