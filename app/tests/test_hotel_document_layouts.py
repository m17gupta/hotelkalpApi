"""Rendering only: canonical payment amounts are supplied, never inferred."""
from copy import deepcopy
import pytest
from app.services.document_templates import list_document_defaults, compile_document, prepare_document_data


def fixture():
    row = next(row for row in list_document_defaults() if row['id']=='default:invoice-hotel:light:v6')
    data = deepcopy(row['data'])
    data['business'].update(gstin='ISSUER-REGISTRATION', tax_id='ISSUER-REGISTRATION')
    inv = data['invoice']
    inv.update(billing_recipient={'kind':'company'}, show_business_tax_id=False,
               badge_text='PROFORMA · NOT A TAX INVOICE', document_type='proforma')
    inv['client']['name']='Synthetic Company'
    inv['stay']['guest_name']='Separate Staying Guest'
    inv['items'][0].update(rate=100, qty=1, nights=1, sourceBookingReference='BOOKING-REF')
    inv['tax'].update(enabled=True, cgst_rate=2.5, sgst_rate=2.5, igst_rate=0)
    inv['payment']={'asOf':'2026-11-03T12:00:00Z','status':'partially_paid','currency':data['currency']['code'],
                    'totalMinor':10500,'paidMinor':2500,'balanceMinor':8000,'matchesDocumentCharges':True}
    return row, data


def test_additive_versions_have_blank_clone_data_and_compiled_previews():
    rows=list_document_defaults()
    assert len([row for row in rows if row['meta']['sourceVersion']=='5.0.0'])==16
    versions=[row for row in rows if row['meta']['sourceVersion']=='6.0.0']
    assert len(versions)==4
    for row in versions:
        assert 'payment' not in row['data']['invoice']
        assert all(item['rate']==0 for item in row['data']['invoice']['items'])
        assert 'Sample Company' not in compile_document(row['html'],row['data'])
        assert 'Sample Company' in row['previewHtml']


def test_recipient_guest_source_and_registration_visibility_do_not_change_tax():
    row,data=fixture();before=deepcopy(data)
    html=compile_document(row['html'],data)
    assert 'Billed to · Company' in html and 'Separate Staying Guest' in html
    assert 'BOOKING-REF' in html and 'PROFORMA · NOT A TAX INVOICE' in html
    assert 'ISSUER-REGISTRATION' not in html and 'CGST' in html and 'SGST' in html
    assert prepare_document_data(data)['invoice']['totals']['total_payable']==105
    assert data==before
    data['invoice']['show_business_tax_id']=True
    assert 'ISSUER-REGISTRATION' in compile_document(row['html'],data)


@pytest.mark.parametrize('status,label', [('unpaid','Unpaid'),('partially_paid','Partially paid'),('paid','Paid'),('refund_due','Refund due'),('unrecorded','Reconciliation required')])
def test_payment_status_comes_from_snapshot(status,label):
    row,data=fixture();data['invoice']['payment']['status']=status
    html=compile_document(row['html'],data)
    assert label in html and '25.00' in html and '80.00' in html
    assert '2026-11-03T12:00:00Z' in html
    assert 'Later collections do not change this saved document.' in html


def test_unknown_payment_currency_and_charge_mismatches_are_explicit():
    row,data=fixture();payment=data['invoice']['payment']
    payment.update(status='unrecorded',paidMinor=None,balanceMinor=None)
    assert 'unavailable until payment records are reconciled' in compile_document(row['html'],data)
    payment['matchesDocumentCharges']=False
    assert 'Linked charge totals differ' in compile_document(row['html'],data)
    payment['currency']='OTHER'
    assert 'Payment currency differs' in compile_document(row['html'],data)
    del data['invoice']['payment']
    assert 'Payment summary at document creation' not in compile_document(row['html'],data)
