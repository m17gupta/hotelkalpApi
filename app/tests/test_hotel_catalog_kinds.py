from app.tests.test_hotel_payment_policy import fixture, record


def test_separate_catalogues_quote_saved_prices_and_order_receipts(client):
    h, db, booking_id, _ = fixture(client, 'catalog-kinds')
    db['document_settings'].update_one({'_id': 'billing'}, {'$set': {'taxes.food.enabled': False}})
    base = '/hotel/workspace/mobile'
    for kind, unit, price in [('kitchen', 'cup', 5000), ('service', 'trip', 20000)]:
        response = client.put(base+'/catalog/mobile-fixture-'+kind, headers=h, json={
            'revision': 0, 'name': 'Tea' if kind == 'kitchen' else 'Station pickup',
            'description': 'Synthetic test item', 'kind': kind, 'unit': unit,
            'currency': 'INR', 'rateMinor': price, 'active': True,
        })
        assert response.status_code == 200, response.text
        rows = client.get(base+'/catalog', headers=h, params={'kind':kind, 'limit':1}).json()
        assert rows['total'] == 1 and rows['items'][0]['kind'] == kind
    assert client.get(base+'/catalog', headers=h).json()['total'] == 2
    payload = {'requestKey':'catalog-order-fixture', 'bookingId':booking_id, 'notes':'Synthetic order',
               'lines':[{'itemId':'mobile-fixture-kitchen','quantity':2}, {'itemId':'mobile-fixture-service','quantity':1}]}
    quote = client.post(base+'/orders/quote', headers=h, json=payload)
    assert quote.status_code == 200, quote.text
    assert quote.json()['subtotalMinor'] == 30000
    payload['quoteHash'] = quote.json()['quoteHash']
    saved = client.post(base+'/orders', headers=h, json=payload)
    assert saved.status_code == 201, saved.text
    order = saved.json()
    assert client.post(base+'/orders', headers=h, json=payload).json()['id'] == order['id']
    kitchen_path = base+'/billing/kitchen/'+order['id']
    service_path = base+'/billing/service/'+order['id']
    payment, receipt = record(client, h, kitchen_path, 4000, 'catalog-receipt-fixture', reference='')
    assert payment['balanceMinor'] == 6000
    assert client.post(kitchen_path+'/payments',headers=h,json=receipt).json()['receivedMinor'] == 4000
    assert client.get(service_path+'/payments',headers=h).json()['balanceMinor'] == 20000
    db['hotel_service_catalog'].update_one({'_id':'mobile-fixture-kitchen'}, {'$set':{'rateMinor':6000}})
    assert client.post(base+'/orders', headers=h, json=payload|{'requestKey':'stale-catalog-quote'}).status_code == 409
    assert db['hotel_service_orders'].find_one({'_id':order['id']})['lines'][0]['rateMinor'] == 5000
