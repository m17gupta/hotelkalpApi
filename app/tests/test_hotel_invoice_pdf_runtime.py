"""Disposable tenants only: downloads cannot create financial records."""
from copy import deepcopy
import json
import pytest
from app.tests.test_hotel_payment_policy import fixture, record
from app.tests.test_hotel_invoice_selection import selection, post
from app.tests.test_hotel_media_scope import setup
from app.api.routes.kalp_hotel import invoices, reservation_groups
from app.services.document_pdf import render_pdf


def financial_state(db):
    return {name: deepcopy(list(db[name].find({}))) for name in (
        'bookings', 'hotel_invoices', 'hotel_finance_events', 'hotel_booking_advances',
        'hotel_invoice_claims', 'hotel_invoice_counters', 'hotel_invoice_numbers',
        'document_settings', 'audit_events')}


@pytest.mark.parametrize('legacy', [False, True])
def test_download_is_fresh_read_only_and_reflects_refund(client, transactional_mongo, monkeypatch, tmp_path, legacy):
    h, db, bid, path = fixture(client, 'pdf-runtime-' + str(legacy).lower())
    if legacy:
        url = '/hotel/booking-invoices/' + bid
        draft = client.post(url, headers=h).json()
        record(client, h, path, 10000, 'pdf-full-payment')
        issued = client.post(url + '/finalize', headers=h, json={'sourceHash': draft['sourceHash'], 'confirmNetCharges': True})
    else:
        draft = post(client, h, selection(bid) | {'documentType': 'tax_invoice'}).json()
        url = '/hotel/invoices/' + draft['id']
        record(client, h, path, 10000, 'pdf-full-payment')
        issued = client.post(url + '/issue', headers=h, json={'source_hash': draft['sourceHash'], 'confirm_net_charges': True})
    assert issued.status_code == 200, issued.text
    invoice_id = bid if legacy else draft['id']
    stored = deepcopy(db['hotel_invoices'].find_one({'_id': invoice_id}))
    # Rates/settings may change; downloads must still render the issued charges.
    db['room_types'].update_one({}, {'$set': {'basePrice': 9999}})
    db['document_settings'].update_one({'_id': 'billing'}, {'$set': {'taxes.hotel.cgst_rate': 45}})
    captured = []
    def renderer(html):
        captured.append(html)
        return render_pdf(html)
    monkeypatch.setattr(invoices if legacy else reservation_groups, 'render_pdf', renderer)
    before = financial_state(db)
    preview = {'booking': client.get('/hotel/bookings/' + bid, headers=h).json(),
               'payment': client.get(path + '/payment-summary', headers=h).json(),
               'history': client.get(path + '/invoices', headers=h).json(), 'invoice': issued.json()}
    for i in range(2):
        response = client.get(url + '/pdf', headers=h)
        assert response.status_code == 200, response.text[:300]
        assert response.headers['content-type'] == 'application/pdf'
        assert response.headers['cache-control'] == 'private, no-store'
        assert response.content.startswith(b'%PDF-') and b'%%EOF' in response.content[-1024:]
        (tmp_path / ('paid-' + str(i) + '.pdf')).write_bytes(response.content)
        assert financial_state(db) == before
    assert len(captured) == 2
    assert 'Current payment status · Paid' in captured[0]
    assert 'Outstanding balance' in captured[0]
    # Removing the generated panel recovers the exact saved document.
    assert stored['html'].split('<div class="inv-footer-section">')[0] in captured[0]
    other, _ = setup(client, 'pdf-other-' + str(legacy).lower())
    assert client.get(url + '/pdf', headers=other).status_code == 404
    assert client.get(url + '/pdf').status_code in (401, 403)
    assert len(captured) == 2
    ledger = client.get('/hotel/finance-ledger/' + invoice_id, headers=h).json()['summary']
    refund = client.post('/hotel/finance-ledger/' + invoice_id, headers=h, json={
        'kind': 'refund', 'amount_minor': 2000, 'currency': 'INR', 'mode': 'recorded', 'method': 'cash',
        'reference': 'synthetic-refund', 'reason': 'Synthetic contract check', 'request_key': 'pdf-refund-only',
        'source_hash': ledger['sourceHash'], 'expected_revision': ledger['revision']})
    assert refund.status_code == 200, refund.text
    before = financial_state(db)
    response = client.get(url + '/pdf', headers=h)
    assert response.status_code == 200, response.text[:300]
    assert 'Current payment status · Partially paid' in captured[-1]
    assert '20.00' in captured[-1] and '80.00' in captured[-1]
    assert financial_state(db) == before
    assert db['hotel_invoices'].find_one({'_id': invoice_id}) == stored
    (tmp_path / 'refund.pdf').write_bytes(response.content)
    (tmp_path / 'refund.html').write_text(captured[-1], encoding='utf-8')
    preview['refundedPayment'] = client.get(path + '/payment-summary', headers=h).json()
    (tmp_path / 'preview.json').write_text(json.dumps(preview), encoding='utf-8')


def test_proforma_download_updates_payment_without_replacing_saved_estimate(client, transactional_mongo, monkeypatch):
    h, db, bid, path = fixture(client, 'pdf-proforma-current')
    doc = post(client, h, selection(bid)).json()
    captured = []
    monkeypatch.setattr(reservation_groups, 'render_pdf', lambda html: captured.append(html) or b'%PDF-test')
    url = '/hotel/invoices/' + doc['id'] + '/pdf'
    before = financial_state(db)
    assert client.get(url, headers=h).status_code == 200
    assert 'Current payment status · Unpaid' in captured[-1]
    assert financial_state(db) == before
    record(client, h, path, 10000, 'proforma-paid')
    before = financial_state(db)
    assert client.get(url, headers=h).status_code == 200
    assert 'Current payment status · Paid' in captured[-1]
    assert financial_state(db) == before
    assert db['hotel_invoices'].find_one({'_id': doc['id']})['html'] == doc['html']


def test_legacy_unknown_payment_never_claims_paid_and_download_errors_are_retryable(client, monkeypatch):
    h, db, bid, path = fixture(client, 'pdf-unknown-payment')
    url = '/hotel/booking-invoices/' + bid
    draft = client.post(url, headers=h).json()
    db['hotel_invoices'].update_one({'_id': bid}, {'$set': {'status': 'issued', 'number': 'LEGACY-1'}})
    captured = []
    monkeypatch.setattr(invoices, 'render_pdf', lambda html: captured.append(html) or b'%PDF-test')
    before = financial_state(db)
    assert client.get(url + '/pdf', headers=h).status_code == 200
    assert 'Current payment status · Not verified' in captured[-1]
    assert financial_state(db) == before
    from fastapi import HTTPException
    def unavailable(_):
        raise HTTPException(503, 'PDF renderer unavailable.')
    monkeypatch.setattr(invoices, 'render_pdf', unavailable)
    assert client.get(url + '/pdf', headers=h).status_code == 503
    assert financial_state(db) == before
