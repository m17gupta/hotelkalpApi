"""Versioned document defaults and the shared Jinja compiler.

Defaults are code-owned, read-only assets. Clones persist full source + data in
the existing tenant CMS store and pin their inherited assets to a version.
"""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
import json
import hashlib
from pathlib import Path
import re

from jinja2 import DictLoader, StrictUndefined, nodes, pass_eval_context
from jinja2.filters import do_replace
from jinja2.sandbox import ImmutableSandboxedEnvironment

ROOT = Path(__file__).resolve().parents[1] / "assets/document_templates"
KINDS = {"invoice": "Invoice", "proposal": "Proposal", "letterhead": "Letterhead", "email-template": "Email", "email-signature": "Email signature"}
POLICY = "default-src 'none'; img-src data: https:; style-src 'unsafe-inline' https:; font-src https: data:; script-src 'none'; base-uri 'none'; form-action 'none'"


@pass_eval_context
def _bounded_replace(context, value, old, new, count=None):
    occurrences = str(value).count(str(old))
    if count is not None:
        occurrences = min(occurrences, max(0, int(count)))
    if len(str(value)) + occurrences * max(0, len(str(new)) - len(str(old))) > 200_000:
        raise ValueError("Text replacement exceeds the supported size")
    return do_replace(context, value, old, new, count)


@lru_cache(maxsize=1)
def _sources():
    return {path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in ROOT.rglob("*.html")}


def _money(value, symbol, grouping):
    amount = Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not amount.is_finite() or abs(amount) > Decimal("1e15"):
        raise ValueError("Currency amount is outside the supported range")
    sign = "-" if amount < 0 else ""
    whole, fraction = f"{abs(amount):.2f}".split(".")
    if grouping == "indian" and len(whole) > 3:
        rest, tail = whole[:-3], whole[-3:]
        groups = []
        while rest:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        whole = ",".join([*groups, tail])
    elif grouping != "indian":
        whole = f"{int(whole):,}"
    return f"{sign}{symbol} {whole}.{fraction}"


def _validate_data(value, depth=0):
    if depth > 12:
        raise ValueError("Document data is too deeply nested")
    if isinstance(value, (list, dict)):
        if len(value) > 100:
            raise ValueError("Document collections are limited to 100 entries")
        for child in value.values() if isinstance(value, dict) else value:
            _validate_data(child, depth + 1)


def prepare_document_data(data: dict) -> dict:
    """Invoice arithmetic is shared by preview, persistence and export.

    Tax rates are explicitly supplied by the business; no tax jurisdiction is
    inferred here. Descriptive amount-in-words is cleared when totals change.
    """
    data = deepcopy(data)
    invoice = data.get("invoice")
    if invoice is None:
        return data
    if not isinstance(invoice, dict) or not isinstance(invoice.get("items"), list):
        raise ValueError("Invoice requires a list of line items")
    if invoice.get('document_purpose') == 'proforma':
        # An estimate never consumes the authoritative invoice number sequence.
        invoice.update(number='PROFORMA DRAFT', badge_text='PROFORMA INVOICE')
        notice = 'Proforma estimate only. Not a tax invoice or proof of payment.'
        invoice['terms'] = [notice, *[term for term in invoice.get('terms', []) if term != notice]]
    subtotal = Decimal("0")
    def number(value):
        value = Decimal(str(value))
        if not value.is_finite() or value < 0 or value > Decimal("1e12"):
            raise ValueError("Invoice values must be finite, non-negative numbers up to 1 trillion")
        return value
    for index, item in enumerate(invoice["items"], 1):
        if not isinstance(item, dict) or "qty" not in item or "rate" not in item:
            raise ValueError("Every invoice item requires a quantity and rate")
        multiplier = number(item.get("nights", 1)) if invoice.get("billing_kind") == "hotel" else Decimal(1)
        amount = (number(item["qty"]) * number(item["rate"]) * multiplier).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        subtotal += amount
        item.update(sno=index, amount=float(amount))
    gross = subtotal
    discount = invoice.get('discount') or {}
    if not isinstance(discount,dict):raise ValueError('Invoice discount must be an object')
    discount_amount=number(discount.get('amount',0)).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
    if discount_amount>subtotal:raise ValueError('Discount cannot exceed invoice charges')
    subtotal-=discount_amount
    tax = invoice.setdefault("tax", {})
    if not isinstance(tax, dict):
        raise ValueError("Invoice tax must be an object")
    if tax.get("enabled", True) and tax.get("igst_rate") and (tax.get("cgst_rate") or tax.get("sgst_rate")):
        raise ValueError("Choose IGST or CGST/SGST, not both")
    total = subtotal
    custom = tax.get('scheme') == 'custom'
    if custom and any(tax.get(key + '_rate') for key in ('cgst','sgst','igst')):
        raise ValueError('Custom tax rules cannot be combined with GST rates')
    tax['custom_totals'] = []
    if custom and tax.get('enabled', True):
        rules = tax.get('rules') or []
        if not 1 <= len(rules) <= 10: raise ValueError('Configure between one and ten labelled tax rules')
        for rule in rules:
            label = str(rule.get('label') or '').strip()
            rate = number(rule.get('rate', 0))
            if not label or len(label) > 80 or rate > 100: raise ValueError('Each tax rule needs a label and a rate from 0 to 100')
            amount = (subtotal * rate / 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            tax['custom_totals'].append({'label':label,'rate':float(rate),'amount':float(amount)})
            total += amount
    for kind in ("cgst", "sgst", "igst"):
        rate = number(tax.get(kind + "_rate", 0))
        if rate > 100:
            raise ValueError("Tax rates must be between 0 and 100")
        amount = (subtotal * rate / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if tax.get("enabled", True) else Decimal(0)
        tax[kind + "_rate"] = float(rate)
        tax[kind + "_amount"] = float(amount)
        total += amount
    totals = invoice.setdefault("totals", {})
    if not isinstance(totals, dict):
        raise ValueError("Invoice totals must be an object")
    if Decimal(str(totals.get("total_payable", -1))) != total:
        totals["amount_in_words"] = ""
    totals.update(taxable_value=float(subtotal), total_payable=float(total))
    if discount_amount:totals.update(subtotal_before_discount=float(gross),discount_amount=float(discount_amount))
    else:
        totals.pop('subtotal_before_discount',None);totals.pop('discount_amount',None)
    if invoice.get("billing_kind"):
        from app.services.invoice_words import amount_in_words
        totals["amount_in_words"] = amount_in_words(total, (data.get("currency") or {}).get("code", "INR"))
    return data


def compile_document(html: str, data: dict) -> str:
    if len(html) > 100_000 or len(json.dumps(data)) > 200_000:
        raise ValueError("Document source or data exceeds the supported size")
    _validate_data(data)
    data = prepare_document_data(data)
    env = ImmutableSandboxedEnvironment(loader=DictLoader(_sources()), autoescape=True, undefined=StrictUndefined)
    # Remove general-purpose helpers; only JSON data, authored macros and money
    # formatting are exposed. A DictLoader cannot access tenant files or URLs.
    env.globals.clear()
    allowed_filters = {"upper", "lower", "title", "capitalize", "trim", "default", "length", "replace", "safe", "escape", "e", "int", "float", "string"}
    env.filters = {key: value for key, value in env.filters.items() if key in allowed_filters}
    env.filters["replace"] = _bounded_replace
    currency = data.get("currency") or {}
    if not isinstance(currency, dict):
        raise ValueError("Currency must be an object")
    env.globals["format_currency"] = lambda amount, symbol=None: _money(amount, symbol if symbol is not None else currency.get("symbol", "₹"), currency.get("grouping", "indian"))
    ast = env.parse(html)
    if list(ast.find_all((nodes.Macro, nodes.CallBlock, nodes.Assign, nodes.AssignBlock, nodes.Concat))):
        raise ValueError("Use prepared data and versioned macros instead of assignments or inline computation")
    for expression in ast.find_all(nodes.Add):
        if not (isinstance(expression.left, nodes.Filter) and expression.left.name == "length" and isinstance(expression.right, nodes.Const) and isinstance(expression.right.value, int) and 0 <= expression.right.value <= 1000):
            raise ValueError("Only length-based section numbering is supported for addition")
    for expression in ast.find_all(nodes.Mod):
        if not isinstance(expression.left, nodes.Const) or expression.left.value != "%02d":
            raise ValueError("Only two-digit row formatting is supported; use format_currency for money")
    allowed_calls = {"format_currency", "watermark", "provider_signature", "client_signature", "social_links", "detail_grid"}
    for call in ast.find_all(nodes.Call):
        if not isinstance(call.node, nodes.Name) or call.node.name not in allowed_calls:
            raise ValueError("Only document-library macro and currency calls are supported")
    def check_loop_depth(node, depth=0):
        depth += isinstance(node, nodes.For)
        if depth > 3:
            raise ValueError("Document loops may nest at most three levels")
        for child in node.iter_child_nodes():
            check_loop_depth(child, depth)
    check_loop_depth(ast)
    if list(ast.find_all((nodes.Pow, nodes.Mul))):
        raise ValueError("Use prepared data instead of multiplication or exponentiation in templates")
    for node in ast.find_all((nodes.Include, nodes.Extends, nodes.Import, nodes.FromImport)):
        if not isinstance(node.template, nodes.Const) or node.template.value not in _sources():
            raise ValueError("Only versioned document assets may be imported")
    if len(list(ast.find_all(nodes.For))) > 20:
        raise ValueError("Too many loops in document source")
    output, size = [], 0
    for chunk in env.from_string(html).generate(**data):
        size += len(chunk)
        if size > 2_000_000:
            raise ValueError("Compiled document exceeds the supported size")
        output.append(chunk)
    result = "".join(output)
    result = re.sub(r"<script\b[^>]*>.*?</script>", "", result, flags=re.S | re.I)
    # Empty optional logos must not show broken-image placeholders in old versions.
    result = re.sub(r'''<img\b[^>]*\bsrc\s*=\s*(["'])\s*\1[^>]*>''', "", result, flags=re.I)
    # The same policy applies to saved HTML exports and sandboxed previews.
    policy = f'<meta http-equiv="Content-Security-Policy" content="{POLICY}">'
    return re.sub(r"<head\b[^>]*>", lambda match: match.group(0) + policy, result, count=1, flags=re.I) if re.search(r"<head\b", result, re.I) else policy + result


@lru_cache(maxsize=1)
def _catalog():
    sample = json.loads((ROOT / "v1/sample.json").read_text(encoding="utf-8"))
    themes = json.loads((ROOT / "v1/themes.json").read_text(encoding="utf-8"))
    result = []
    for theme in ("light", "dark"):
        for kind, label in KINDS.items():
            data = {"business": deepcopy(sample["business"]), "currency": deepcopy(sample["currency"]), "theme": deepcopy(themes[theme]), ("signature" if kind == "email-signature" else "email" if kind == "email-template" else kind): deepcopy(sample["signature" if kind == "email-signature" else "email" if kind == "email-template" else kind])}
            html = _sources()[f"v1/themes/{theme}/{kind}.html"]
            item = {"id": f"default:{kind}:{theme}:v1", "name": f"{label} · {theme.title()}", "html": html, "data": data, "type": "type-main", "category": "main", "createdAt": 0,
                    "meta": {"engine": "jinja2", "defaultTemplate": True, "sourceTemplateId": f"default:{kind}:{theme}:v1", "sourceVersion": "1.0.0", "sourceChecksum": "sha256:" + hashlib.sha256(json.dumps({"source": html, "base": _sources()[f"v1/themes/{theme}/base.html"], "macros": _sources()["v1/macros.html"]}, sort_keys=True).encode()).hexdigest(), "documentKind": kind, "theme": theme, "sampleData": True},
                    "previewHtml": compile_document(html, data)}
            result.append(item)
    from app.services.invoice_catalog import invoice_defaults
    from app.services.reference_document_catalog import reference_defaults
    from app.services.hotel_document_catalog import hotel_document_defaults
    references = reference_defaults(ROOT, themes, _sources(), compile_document)
    from app.services.invoice_design_styles import invoice_design_defaults
    designs = invoice_design_defaults(references, _sources(), compile_document)
    return [*result, *invoice_defaults(sample, themes, _sources(), compile_document), *references,
            *hotel_document_defaults(references, _sources(), compile_document), *designs]


def list_document_defaults():
    return deepcopy(_catalog())


def validate_document_copy(payload: dict) -> dict:
    """All CMS consumers share save-time validation and content fingerprints."""
    if (payload.get("meta") or {}).get("engine") != "jinja2":
        return payload
    data = deepcopy(payload.get('data') or {})
    if (payload.get('meta') or {}).get('documentPurpose') == 'proforma':
        if not isinstance(data.get('invoice'), dict):
            raise ValueError('Proforma requires invoice data')
        data['invoice']['document_purpose'] = 'proforma'
    payload = {**payload, "data": prepare_document_data(data)}
    rendered = compile_document(payload.get("html") or "", payload.get("data") or {})
    canonical = json.dumps({"html": payload.get("html"), "data": payload.get("data"), "renderedHtml": rendered}, sort_keys=True, separators=(",", ":"))
    return {**payload, "meta": {**payload["meta"], "revision": payload["meta"].get("revision", 1), "defaultTemplate": False, "engineVersion": "1", "dataSchemaVersion": "1", "contentChecksum": "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()}}


def default_library_items():
    """Read-only projection into the platform's existing governed catalog."""
    return [{"templateId": item["id"], "key": item["id"], "name": item["name"], "summary": "Versioned default document with compiled sample preview. Clone in Document Builder to customize.", "category": "business-documents", "tags": [item["meta"]["documentKind"], item["meta"]["theme"], "default"], "keywords": [item["name"], "document", "default"], "verticals": ["all"], "artifactType": "proposal" if item["meta"]["documentKind"] == "proposal" else "document", "visibility": "shared", "authorityScope": "platform", "tenantId": None, "customizationScope": "full", "latestRevisionId": item["id"] + (":" + item["meta"]["sourceVersion"] if item["meta"].get("sourceVersion") in {"5.0.0", "6.0.0", "7.0.0"} else ":1.0.0"), "latestVersion": item["meta"]["sourceVersion"] if item["meta"].get("sourceVersion") in {"5.0.0", "6.0.0", "7.0.0"} else "1.0.0", "latestStatus": "approved", "consumer": "document-builder", "previewHtml": item["previewHtml"]} for item in _catalog()]
