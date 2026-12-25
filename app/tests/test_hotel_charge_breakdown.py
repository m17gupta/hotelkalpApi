from app.services.kalp_hotel.charge_breakdown import breakdown


def test_exact_rounded_tax_components_and_credit_reconcile_with_payment():
    document = {'data': {'invoice': {
        'totals': {'taxable_value': 1200, 'total_payable': 1259.76},
        'tax': {'cgst_rate': 2.49, 'cgst_amount': 29.88, 'sgst_rate': 2.49, 'sgst_amount': 29.88},
    }}}
    rows = breakdown(document, 125976)
    assert [r['amountMinor'] for r in rows] == [120000, 2988, 2988]
    assert sum(r['amountMinor'] for r in rows) == 125976
    credited = breakdown(document, 120976)
    assert credited[-1]['amountMinor'] == -5000
    assert sum(r['amountMinor'] for r in credited) == 120976


def test_no_tax_custom_tax_and_incomplete_history_are_truthful():
    assert breakdown(None, 10000) == []
    assert breakdown({'data': {'invoice': {'totals': {'total_payable': 100}}}}, 10000) == []
    invoice = {'totals': {'taxable_value': 100, 'total_payable': 100}, 'tax': {}}
    assert breakdown({'data': {'invoice': invoice}}, 10000) == [{'label': 'Charges before tax', 'amountMinor': 10000}]
    invoice['totals']['total_payable'] = 105
    assert breakdown({'data': {'invoice': invoice}}, 10500) == []
    invoice['tax']['custom_totals'] = [{'label': 'Local tax', 'rate': 5, 'amount': 5}]
    rows = breakdown({'data': {'invoice': invoice}}, 10500)
    assert rows[-1]['label'] == 'Local tax (5%)'
    assert sum(r['amountMinor'] for r in rows) == 10500
