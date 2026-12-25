"""One invoice design, three table schemas. Frozen versions remain renderable."""
from copy import deepcopy
import hashlib
import json

def invoice_defaults(sample, themes, sources, compile_document):
    result = []
    for theme in ("light", "dark", "classic"):
        for kind in ("general", "hotel", "food"):
            data = {key: deepcopy(sample[key]) for key in ("business", "currency", "invoice")}
            data["theme"] = deepcopy(themes["light" if theme == "classic" else theme])
            if theme == "classic":
                data["theme"].update(accent="#111111", accent_hover="#333333", bg_surface="#ffffff", bg_elevated="#f8f9fa", text_primary="#111111", text_secondary="#555555", border="#cccccc")
            invoice = data["invoice"]
            invoice.update(billing_kind=kind, tax_source="override", stay={"guest_name": "Sample Guest", "check_in": "2026-09-08", "check_out": "2026-09-10", "guests": 2, "registration_number": "REG-SAMPLE", "plan": "Room only"}, dining={"table": "T-01", "order_number": "ORDER-SAMPLE", "service": "Dine-in"})
            invoice["tax"]["enabled"] = False
            if kind != "hotel":
                invoice.pop("stay")
            if kind != "food":
                invoice.pop("dining")
            if kind == "hotel":
                invoice["items"] = [{"sno": 1, "name": "Deluxe room", "description": "Room charges", "date_range": "08 Sep - 10 Sep 2026", "room": "205", "occupancy": "Double", "nights": 2, "qty": 1, "rate": 2500, "amount": 5000}]
            elif kind == "food":
                invoice["items"] = [{"sno": i, "name": name, "description": "", "hsn": "", "qty": qty, "rate": rate, "amount": qty * rate} for i, (name, qty, rate) in enumerate((("Dal fry", 1, 220), ("Mixed vegetables", 1, 250), ("Tawa roti", 5, 20)), 1)]
            version = "v3" if theme == "classic" else "v2"
            html = sources[f"{version}/invoice.html"]
            template_id = f"default:invoice-{kind}:{theme}:{version}"
            result.append({"id": template_id, "name": f"{kind.title()} invoice · {theme.title()}", "html": html, "data": data, "type": "type-main", "category": "main", "createdAt": 0, "meta": {"engine": "jinja2", "defaultTemplate": True, "sourceTemplateId": template_id, "sourceVersion": "3.0.0" if theme == "classic" else "2.0.0", "sourceChecksum": "sha256:" + hashlib.sha256(json.dumps({"source": html, "base": sources["v1/themes/light/base.html"], "macros": sources["v1/macros.html"]}, sort_keys=True).encode()).hexdigest(), "documentKind": "invoice", "billingKind": kind, "theme": theme, "sampleData": True}, "previewHtml": compile_document(html, data)})
    # New country-aware templates. The existing v2/v3 sources remain frozen.
    for item in list(result):
        value = deepcopy(item)
        identifier = value['id'].rsplit(':',1)[0] + ':v4'
        html = sources['v4/invoice.html']
        value.update(id=identifier, html=html, name=value['name'] + ' · Country aware')
        value['data']['business'].update(registration_country='',tax_id='',tax_label='Tax ID')
        value['meta'].update(sourceTemplateId=identifier,sourceVersion='4.0.0',sourceChecksum='sha256:'+hashlib.sha256(html.encode()).hexdigest())
        value['previewHtml'] = compile_document(html,value['data'])
        result.append(value)
    return result
