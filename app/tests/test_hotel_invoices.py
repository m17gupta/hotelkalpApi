"""Synthetic business configuration; no live invoice or tax assumptions."""
import pytest
from bson import ObjectId
from app.tests.test_hotel_media_scope import setup
from app.services.billing_defaults import BillingSettings
from app.tests.test_hotel_payment_policy import record

@pytest.mark.parametrize("template_id", ["default:invoice-hotel:light:v2", "default:invoice-hotel:light:v5", "default:invoice-folio:light:v5"])
def test_booking_invoice_review_finalization_snapshot_and_real_pdf(client, tmp_path, transactional_mongo, template_id, monkeypatch):
    from app.api.routes.kalp_hotel import invoices as invoice_routes
    from app.db import mongo
    monkeypatch.setattr(invoice_routes,'get_unscoped_motor_database',mongo.get_runtime_motor_database)
    headers, db = setup(client, 'hotel-invoice-fixture')
    booking = ObjectId()
    db['bookings'].insert_one({'_id': booking, 'bookingRef': 'TEST-ONLY', 'guestName': 'Synthetic Guest', 'guestEmail': 'fixture@example.invalid', 'roomTypeName': 'Synthetic room', 'checkIn': '2026-09-15', 'checkOut': '2026-09-17', 'nights': 2, 'adults': 1, 'currency': 'INR', 'totalRoomCost': 100.10, 'totalMealCost': 20.20, 'grandTotal': 120.30, 'status': 'confirmed'})
    db['bookings'].update_one({'_id':booking},{'$set':{'roomNumber':'ROOM-FIXTURE-301'}})
    path = '/hotel/booking-invoices/' + str(booking)
    assert client.get(path, headers=headers).json() is None
    assert client.post(path, headers=headers).status_code == 422
    settings = BillingSettings().model_dump()
    settings["templates"]["hotel"] = template_id
    settings.update(revision=1, gstin='SYNTHETIC-TEST-ONLY', logoMode='none')
    settings['taxes']['hotel'].update(enabled=True, cgst_rate=2.5, sgst_rate=2.5)
    db['document_settings'].insert_one({'_id': 'billing', **settings})
    db['hotel_settings'].insert_one({'_id': ObjectId(), 'name': 'Synthetic Hotel', 'address': 'Test-only address', 'city': 'Fixture City'})
    drafted = client.post(path, headers=headers)
    assert drafted.status_code == 200, drafted.text
    draft = drafted.json()
    assert all(not item.get('room') for item in draft['data']['invoice']['items'])
    assert 'ROOM-FIXTURE-301' not in draft['html']
    assert db['bookings'].find_one({'_id':booking})['roomNumber']=='ROOM-FIXTURE-301'
    assert draft['status'] == 'draft' and draft['data']['invoice']['totals']['total_payable'] == 126.32
    assert 'Test-only address' in draft['html'] and 'Stay charge' in draft['html']
    assert 'Sample Client' not in draft['html'] and 'Payment due within 30 days' not in draft['html']
    assert client.post(path, headers=headers).json()['sourceHash'] == draft['sourceHash']
    assert db['hotel_invoices'].count_documents({}) == 1
    assert client.get(path + '/pdf', headers=headers).status_code == 409
    payload = {'sourceHash': draft['sourceHash'], 'confirmNetCharges': True}
    assert client.post(path + '/finalize', headers=headers, json=payload | {'confirmNetCharges': False}).status_code == 422
    db['bookings'].update_one({'_id': booking}, {'$set': {'guestName': 'Updated Synthetic Guest'}})
    assert client.post(path + '/finalize', headers=headers, json=payload).status_code == 409
    draft = client.post(path + '?refresh=true', headers=headers).json()
    payload['sourceHash'] = draft['sourceHash']
    record(client,headers,'/hotel/workspace/mobile/bookings/'+str(booking),12632,'invoice-fixture-receipt')
    finalized = client.post(path + '/finalize', headers=headers, json=payload)
    assert finalized.status_code == 200, finalized.text
    issued = finalized.json()
    assert issued['status'] == 'issued' and issued['paymentStatus'] == 'unreconciled'
    assert client.post(path + '/finalize', headers=headers, json=payload).json()['number'] == issued['number']
    assert db['hotel_invoice_counters'].find_one({})['value'] == 1
    db['bookings'].update_one({'_id': booking}, {'$set': {'grandTotal': 999}})
    assert client.post(path + '?refresh=true', headers=headers).json()['html'] == issued['html']
    assert client.get(path, headers=headers).json()['data']['invoice']['totals']['total_payable'] == 126.32
    listing = client.get('/hotel/booking-invoices', headers=headers).json()
    assert listing['items'] and all('html' not in item for item in listing['items'])
    assert client.get(path, headers=headers | {'x-tenant-db': 'foreign'}).status_code == 403
    assert client.post(path + '/finalize', json=payload).status_code in [401, 403]
    pdf = client.get(path + '/pdf', headers=headers)
    assert pdf.status_code == 200, pdf.text[:200] if pdf.status_code != 200 else ''
    assert pdf.content.startswith(b'%PDF-') and pdf.headers['cache-control'] == 'private, no-store'
    (tmp_path / 'hotel-invoice-synthetic.pdf').write_bytes(pdf.content)


def test_defaults_tax_override_and_distinct_series_preserve_issued(client, transactional_mongo):
    headers, db = setup(client, 'hotel-tax-choice-fixture')
    endpoint='/cms/proposal-builder/billing/settings'
    # No row is not an explicit tax-off decision.
    initial=client.get(endpoint,headers=headers)
    assert initial.status_code == 200, initial.text
    assert initial.json()['data']['taxChoicesConfirmed']['hotel'] is False
    seeded=client.post(endpoint+'/initialize',headers=headers)
    assert seeded.status_code == 200, seeded.text
    config=seeded.json()['data']
    assert config['taxes']['hotel']['enabled'] is True
    assert config['taxes']['hotel']['cgst_rate'] == config['taxes']['hotel']['sgst_rate'] == 2.5
    assert config['gstin'] == ''
    db['hotel_settings'].insert_one({'_id':ObjectId(),'name':'Test Hotel','address':'Test address','city':'Test City'})
    def booking():
        bid=ObjectId()
        db['bookings'].insert_one({'_id':bid,'guestName':'Test Guest','checkIn':'2026-09-15','checkOut':'2026-09-17','nights':2,'adults':1,'currency':'INR','totalRoomCost':100,'totalMealCost':0,'grandTotal':100,'status':'confirmed'})
        return '/hotel/booking-invoices/'+str(bid)
    path=booking()
    assert client.post(path,headers=headers).status_code == 422  # actual GSTIN missing
    off=client.post(path,headers=headers,json={'gstEnabled':False}).json()
    assert off['data']['invoice']['totals']['total_payable']==100
    assert off['gstOverride'] is False
    assert db['hotel_invoice_counters'].count_documents({})==0
    current=client.get(endpoint,headers=headers).json()['data']
    assert current['taxes']['hotel']['cgst_rate']==2.5, current
    current['gstin']='SYNTHETIC-TEST-ONLY'
    assert client.put(endpoint,headers=headers,json=current).status_code==200
    response=client.post(path+'?refresh=true',headers=headers,json={'gstEnabled':True})
    assert response.status_code==200, response.text
    on=response.json()
    assert on['data']['invoice']['totals']['total_payable']==105
    assert on['sourceHash']!=off['sourceHash']
    assert db['hotel_invoice_counters'].count_documents({})==0
    off=client.post(path+'?refresh=true',headers=headers,json={'gstEnabled':False}).json()
    record(client,headers,'/hotel/workspace/mobile/bookings/'+path.rsplit('/',1)[-1],10000,'tax-off-fixture-receipt')
    issued=client.post(path+'/finalize',headers=headers,json={'sourceHash':off['sourceHash'],'confirmNetCharges':True}).json()
    assert issued['number'].startswith('HT-') and not issued['number'].startswith('HT-GST-')
    assert issued['data']['invoice']['tax']['enabled'] is False
    assert client.post(path+'?refresh=true',headers=headers,json={'gstEnabled':True}).json()['html']==issued['html']
    second=booking(); draft=client.post(second,headers=headers).json()
    record(client,headers,'/hotel/workspace/mobile/bookings/'+second.rsplit('/',1)[-1],10500,'tax-on-fixture-receipt')
    gst=client.post(second+'/finalize',headers=headers,json={'sourceHash':draft['sourceHash'],'confirmNetCharges':True}).json()
    assert gst['number'].startswith('HT-GST-') and gst['number'].endswith('000001')
    assert 'GST INVOICE' in gst['html']
    before=db['document_settings'].find_one({'_id':'billing'})
    assert client.post(endpoint+'/initialize',headers=headers).status_code==200
    assert db['document_settings'].find_one({'_id':'billing'})==before


def test_booking_invoice_reconciles_tax_exclusive_quoted_total(client, transactional_mongo):
    headers, db = setup(client, 'hotel-tax-reconcile-fixture')
    from bson import ObjectId
    db['hotel_settings'].insert_one({'_id': ObjectId(), 'name': 'Test Hotel', 'address': 'Test address', 'city': 'Test City'})
    endpoint = '/cms/proposal-builder/billing/settings'
    assert client.post(endpoint + '/initialize', headers=headers).status_code == 200
    cfg = client.get(endpoint, headers=headers).json()['data']
    cfg['gstin'] = 'SYNTHETIC-TEST-ONLY'
    assert client.put(endpoint, headers=headers, json=cfg).status_code == 200

    valid_bid = ObjectId()
    db['bookings'].insert_one({
        '_id': valid_bid, 'guestName': 'Tax Exclusive Guest', 'checkIn': '2026-09-15', 'checkOut': '2026-09-17',
        'nights': 2, 'adults': 1, 'currency': 'INR', 'totalRoomCost': 3000, 'totalMealCost': 200,
        'taxAmount': 160, 'pricesIncludeTax': False, 'grandTotal': 3360, 'status': 'confirmed',
    })
    res = client.post(f'/hotel/booking-invoices/{valid_bid}', headers=headers)
    assert res.status_code == 200, res.text
    assert res.json()['data']['invoice']['totals']['total_payable'] == 3360

    invalid_bid = ObjectId()
    db['bookings'].insert_one({
        '_id': invalid_bid, 'guestName': 'Mismatched Guest', 'checkIn': '2026-09-15', 'checkOut': '2026-09-17',
        'nights': 2, 'adults': 1, 'currency': 'INR', 'totalRoomCost': 3000, 'totalMealCost': 200,
        'taxAmount': 160, 'pricesIncludeTax': False, 'grandTotal': 3500, 'status': 'confirmed',
    })
    bad = client.post(f'/hotel/booking-invoices/{invalid_bid}', headers=headers)
    assert bad.status_code == 422
