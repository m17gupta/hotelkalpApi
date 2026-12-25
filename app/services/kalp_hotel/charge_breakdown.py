"""Read-only display breakdown from canonical compiled invoice amounts."""
from decimal import Decimal, InvalidOperation


def breakdown(document, payable_minor):
    invoice = (document or {}).get('data', {}).get('invoice', {})
    totals, tax = invoice.get('totals', {}), invoice.get('tax', {})
    def minor(value):
        number = Decimal(str(value)) * 100
        if not number.is_finite() or number != number.to_integral_value() or number < 0:
            raise ValueError()
        return int(number)
    try:
        base = minor(totals['taxable_value'])
        total = minor(totals['total_payable'])
        rows = [{'label': 'Charges before tax', 'amountMinor': base}]
        if totals.get('discount_amount'):
            discount=minor(totals['discount_amount']);gross=minor(totals['subtotal_before_discount'])
            if gross-discount!=base:return []
            rows=[{'label':'Charges before discount','amountMinor':gross},{'label':'Discount · '+str((invoice.get('discount') or {}).get('label') or ''),'amountMinor':-discount}]
        for kind in ('cgst', 'sgst', 'igst'):
            amount = minor(tax.get(kind + '_amount', 0))
            if amount:
                rows.append({'label': kind.upper() + ' (' + str(tax.get(kind + '_rate', 0)) + '%)', 'amountMinor': amount})
        for rule in tax.get('custom_totals', []):
            amount = minor(rule['amount'])
            if amount:
                rows.append({'label': str(rule['label']) + ' (' + str(rule['rate']) + '%)', 'amountMinor': amount})
        # Never manufacture a tax explanation for incomplete historical documents.
        if sum(row['amountMinor'] for row in rows) != total:
            return []
        if payable_minor != total:
            rows.append({'label': 'Invoice credits / adjustments', 'amountMinor': payable_minor - total})
        return rows
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return []
