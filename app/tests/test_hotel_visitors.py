from app.tests.test_hotel_payment_policy import fixture
from app.tests.test_hotel_floor_settings import isolated_property_database
from app.core.hotel_staff import staff_permissions


def test_visitor_arrival_replay_departure_and_validation(client):
    headers, db, bid, _ = fixture(client, 'visitor-log')
    path = '/hotel/workspace/mobile/visitors'
    payload = {'requestKey':'visitor-arrival-one','bookingId':bid,'name':'Synthetic Visitor','phone':'9000000011','accompanying':1}
    assert client.post(path, headers=headers, json=payload).status_code == 409
    db['bookings'].update_one({'_id':bid},{'$set':{'status':'checked_in'}})
    response = client.post(path, headers=headers, json=payload)
    assert response.status_code == 201, response.text
    row = response.json()
    assert row['status'] == 'visiting' and row['revision'] == 1
    assert 'requestFingerprint' not in row
    assert client.post(path, headers=headers, json=payload).json()['id'] == row['id']
    assert db['hotel_visitors'].count_documents({}) == 1
    assert client.post(path, headers=headers, json=payload|{'name':'Changed visitor'}).status_code == 409
    assert client.post(path, headers=headers, json=payload|{'requestKey':'invalid-visitor','accompanying':-1}).status_code == 422
    assert client.post(path, json=payload).status_code in (401,403)
    assert client.get(path,headers=headers,params={'search':'synthetic'}).json()['total'] == 1
    assert client.get(path,headers=headers,params={'search':'.*'}).json()['total'] == 0
    departure = path+'/'+row['id']+'/departure'
    assert client.post(departure,headers=headers,json={'expectedRevision':9}).status_code == 409
    result = client.post(departure,headers=headers,json={'expectedRevision':1})
    assert result.status_code == 200, result.text
    assert result.json()['status'] == 'departed' and result.json()['departedAt']
    assert client.post(departure,headers=headers,json={'expectedRevision':1}).json()['revision'] == 2


def test_staff_ceiling_preserves_operations_and_removes_configuration_without_granting_access():
    grants = ['hotel.reservations.read','hotel.reservations.manage','hotel.operations.manage','hotel.finance.read',
              'hotel.rooms.read','hotel.rooms.manage','hotel.properties.manage','publishing.pages.read',
              'publishing.blueprints.manage','ai.connections.read','commerce.orders.manage']
    for role in ('tenant_staff',):
        actual = staff_permissions(role, grants, 'hotel')
        assert set(actual) == {'hotel.reservations.read','hotel.reservations.manage','hotel.operations.manage','hotel.finance.read','hotel.rooms.read'}
        assert staff_permissions(role, [], 'hotel') == []
    assert staff_permissions('tenant_admin', grants, 'hotel') == grants
    assert staff_permissions('staff', grants, 'commerce') == grants
    assert 'commerce.orders.manage' in staff_permissions('tenant_staff', grants, 'hotel,commerce')


def test_housekeeping_and_legacy_extended_are_narrowed_to_rooms_and_operations():
    grants=['hotel.rooms.read','hotel.operations.read','hotel.operations.manage','hotel.finance.read','hotel.reservations.read','publishing.pages.manage']
    for role in ('staff','hotel_housekeeping'):
        assert staff_permissions(role,grants,'hotel') == ['hotel.operations.manage','hotel.operations.read','hotel.rooms.read']
