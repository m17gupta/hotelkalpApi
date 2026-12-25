from copy import deepcopy
from datetime import date
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from app.services.travel_supplier_stays import RequestStay, UpdateStay, validate_request, guard_booking_change, customer_stays
from app.services.travel_cancellation import validate as validate_cancellation


def booking():
    return {'revision': 1, 'status': 'draft', 'departure_date': '2027-08-10', 'return_date': '2027-08-12',
            'customer_id': 'customer', 'currency': 'INR', 'travelers': [{'id': 'one', 'name': 'Sample', 'age_group': 'adult'}]}


def payload(**changes):
    return RequestStay(**({'booking_revision': 1, 'request_key': 'supplier-request-1', 'hotel_id': 'hotel',
        'check_in': '2027-08-10', 'check_out': '2027-08-11', 'room_description': 'Double room',
        'room_count': 1, 'traveler_ids': ['one'], 'evidence': 'Fictional request'} | changes))


@pytest.mark.parametrize('change,code', [('operated',422),('catalogue',422),('disabled',422),('foreign_traveler',422),('outside_trip',422),('revision',409),('confirmed',409),('overlap',409)])
def test_invalid_supplier_request_cannot_claim_inventory_or_foreign_travellers(change, code):
    b=booking(); h={'hotel_binding': {'mode': 'partner'}}; p=payload()
    if change in {'operated','catalogue'}: h['hotel_binding']['mode']=change
    if change=='disabled': h['enabled']=False
    if change=='foreign_traveler': p=payload(traveler_ids=['foreign'])
    if change=='outside_trip': p=payload(check_out='2027-08-13')
    if change=='revision': b['revision']=2
    if change=='confirmed': b['status']='confirmed'
    if change=='overlap': b['supplier_stays']=[p.model_dump(mode='json')|{'status':'requested'}]
    before=deepcopy(b)
    with pytest.raises(HTTPException) as error: validate_request(b,h,p)
    assert error.value.status_code==code and b==before


def test_adjacent_stays_and_cancelled_history_allow_new_request():
    b=booking(); h={'hotel_binding': {'mode':'partner'}}
    b['supplier_stays']=[payload().model_dump(mode='json')|{'status':'confirmed'}]
    validate_request(b,h,payload(check_in='2027-08-11',check_out='2027-08-12'))
    b['supplier_stays'][0]['status']='cancelled'
    validate_request(b,h,payload())


@pytest.mark.parametrize('status',['requested','cancellation_requested'])
def test_pending_supplier_stay_blocks_confirmation_and_trip_cancellation(status):
    b=booking(); b['supplier_stays']=[{'status':status}]
    with pytest.raises(HTTPException): guard_booking_change(b,b|{'status':'confirmed'})
    with pytest.raises(HTTPException): guard_booking_change(b,b|{'status':'cancelled'})
    with pytest.raises(HTTPException): validate_cancellation({'booking':b},[])


def test_confirmed_stay_freezes_roster_but_allows_trip_confirmation():
    b=booking(); b['supplier_stays']=[{'status':'confirmed'}]
    guard_booking_change(b,b|{'status':'confirmed'})
    with pytest.raises(HTTPException): guard_booking_change(b,b|{'travelers':[]})
    b['supplier_stays'][0]['status']='cancelled'
    guard_booking_change(b,b|{'status':'cancelled'})


def test_customer_projection_excludes_staff_evidence_and_supplier_references():
    b=booking(); b['supplier_stays']=[payload().model_dump(mode='json')|{'hotel_name':'Partner hotel',
        'status':'confirmed','history':[{'reference':'PRIVATE','evidence':'PRIVATE'}], 'request_hash':'PRIVATE'}]
    public=customer_stays(b)[0]
    assert set(public)=={'hotel_name','check_in','check_out','room_description','room_count','status','travelers_count','fulfilment'}
    assert public['travelers_count']==1 and 'PRIVATE' not in str(public)


def test_duplicate_travellers_boolean_rooms_and_blank_evidence_rejected():
    for changes in [{'traveler_ids':['one','one']},{'room_count':True},{'evidence':'   '},{'check_out':'2027-08-10'}]:
        with pytest.raises(ValidationError): payload(**changes)
    with pytest.raises(ValidationError): UpdateStay(expected_revision=1,request_key='evidence-key',status='confirmed',reference='   ',evidence='Evidence')


def test_supplier_routes_require_staff_grant_and_reject_foreign_tenant(client, db_session):
    from app.tests.test_travel_authoring_access import setup_travel
    from app.tests.test_identity_review_20260911 import identity
    tenant, owner = setup_travel(client, db_session)
    _, viewer = identity(client, db_session, 'viewer', tenant=tenant.id)
    route='/travel/bookings/unowned/supplier-stays'
    assert client.get(route).status_code==401
    assert client.post(route, headers=viewer, json=payload().model_dump(mode='json')).status_code==403
    assert client.get(route, headers={**owner, 'x-tenant-db':'foreign_database'}).status_code==403
