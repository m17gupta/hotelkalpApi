"""Read-only PDF presentation: saved invoice content plus current settlement.

Never call draft/snapshot/issue here. Current room rates, tax settings and
customer profiles must not rewrite an already issued document.
"""
from datetime import datetime, UTC
import re

from fastapi import HTTPException
from app.services.document_templates import compile_document
from app.services.kalp_hotel.invoice_selection import payment_summary


PAYMENT_PANEL = """
<section data-kalp-current-payment style="margin:16px 24px;padding:14px 18px;border:1px solid #cbd5e1;border-radius:6px;background:#f8fafc;color:#172554;font:12px Arial,sans-serif;break-inside:avoid">
  <div style="display:flex;justify-content:space-between;gap:12px;margin-bottom:10px">
    <strong>Current payment status · {{ status_label }}</strong>
    <span>{{ number }}</span>
  </div>
  {% if payment.paidMinor is not none and payment.balanceMinor is not none %}
  <table style="width:100%;border-collapse:collapse;font-size:12px"><tr>
    <td>Confirmed paid<br><strong>{{ format_currency(payment.paidMinor / 100) }}</strong></td>
    <td>Outstanding balance<br><strong>{{ format_currency(payment.balanceMinor / 100) }}</strong></td>
    {% if payment.refundedMinor %}<td>Refunded<br><strong>{{ format_currency(payment.refundedMinor / 100) }}</strong></td>{% endif %}
    {% if payment.creditedMinor %}<td>Credits<br><strong>{{ format_currency(payment.creditedMinor / 100) }}</strong></td>{% endif %}
    {% if payment.refundDueMinor %}<td>Refund due<br><strong>{{ format_currency(payment.refundDueMinor / 100) }}</strong></td>{% endif %}
  </tr></table>
  {% else %}<p>Payment history needs reconciliation. A saved invoice alone does not confirm payment.</p>{% endif %}
  {% if payment.matchesDocumentCharges == false %}<p style="margin-top:8px">Current linked charges differ from this saved document.</p>{% endif %}
  <p style="margin-top:10px;font-size:10px;color:#475569">As of {{ as_of }} UTC · Original invoice number and charges retained.</p>
</section>
"""


async def runtime_html(name, doc):
    html = doc.get('html')
    if not isinstance(html, str) or not html.strip():
        raise HTTPException(409, 'Saved invoice content is unavailable. Review the original record before downloading.')
    try:
        payment = await payment_summary(name, doc)
    except HTTPException as error:
        if error.status_code not in {404, 409, 422}:
            raise
        # Historical documents remain available when their separate payment
        # history needs reconciliation. Never present unknown as paid.
        payment = {'status': 'unrecorded', 'paidMinor': None, 'balanceMinor': None,
                   'matchesDocumentCharges': None}
    labels = {'paid': 'Paid', 'unpaid': 'Unpaid', 'partially_paid': 'Partially paid',
              'refund_due': 'Refund due', 'unrecorded': 'Not verified',
              'simulation': 'Simulation — no recorded funds', 'credited': 'Settled by credit'}
    payment = {'refundedMinor': 0, 'creditedMinor': 0, 'refundDueMinor': 0, **payment}
    panel = compile_document(PAYMENT_PANEL, {
        'currency': doc.get('data', {}).get('currency', {}), 'payment': payment,
        'status_label': labels.get(payment['status'], 'Not verified'),
        'number': doc.get('number', ''), 'as_of': datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S'),
    })
    # Canonical Hotel layouts place this beside totals; custom/legacy layouts
    # retain all saved content and receive the current summary at the end.
    anchor = re.search(r'<div\b[^>]*class=["\']inv-footer-section["\'][^>]*>', html, re.I)
    if not anchor:
        anchor = re.search(r'</body\s*>', html, re.I)
    at = anchor.start() if anchor else len(html)
    return html[:at] + panel + html[at:]
