from app.tests.test_travel_authoring_access import setup_travel
from app.core.config import get_settings
from app.db.mongo import get_runtime_mongo_database


def test_pending_stay_blocks_confirmation_without_losing_completed_stay(client, db_session):
    tenant, headers = setup_travel(client, db_session)
    db = get_runtime_mongo_database(get_settings(), database_name=tenant.mongo_db_name)
    customer = client.post('/travel/customers', headers=headers, json={'name': 'Group organiser'}).json()
    payload = {'customer_id': customer['id'], 'title': 'Two hotel trip',
        'travelers': [{'id': 'adult', 'name': 'Sample Adult'}], 'base_amount_minor': 100000,
        'departure_date': '2027-05-10', 'return_date': '2027-05-12',
        'itinerary_days': [{'day_number': 1, 'title': 'Arrival'}]}
    created = client.post('/travel/bookings', headers=headers, json=payload)
    assert created.status_code == 201, created.text
    booking = created.json()
    plans = db['travel_hotel_allocation_plans']
    plans.insert_many([{'_id': 'first', 'booking_id': booking['id'], 'status': 'reserved'},
        {'_id': 'second', 'booking_id': booking['id'], 'status': 'planned'},
        {'_id': 'unrelated', 'booking_id': 'other-booking', 'status': 'planned'}])
    path = '/travel/bookings/' + booking['id']
    edit = payload | {'revision': booking['revision'], 'status': 'confirmed'}
    rejected = client.put(path, headers=headers, json=edit)
    assert rejected.status_code == 409, rejected.text
    assert 'every saved Hotel plan' in rejected.json()['detail']
    current = client.get(path, headers=headers).json()
    assert current['revision'] == booking['revision'] and current['status'] == 'draft'
    assert plans.find_one({'_id': 'first'})['status'] == 'reserved'
    plans.update_one({'_id': 'second'}, {'$set': {'status': 'reserved'}})
    confirmed = client.put(path, headers=headers, json=edit)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['status'] == 'confirmed'
    assert plans.find_one({'_id': 'unrelated'})['status'] == 'planned'
