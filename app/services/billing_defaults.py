"""Business-scoped invoice presentation and explicitly supplied tax defaults."""
from copy import deepcopy
from datetime import datetime, UTC
from typing import Literal
from pydantic import BaseModel, Field, model_validator
from bson import ObjectId
from fastapi import HTTPException
from app.services.document_templates import list_document_defaults
from app.services.kalp_hotel.order_numbering import OrderNumbering
from app.services.hotel_invoice_numbering import HotelNumbering, validate_setup
from app.services.invoice_signature import InvoiceSignature


class LabelledTaxRule(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    rate: float = Field(ge=0, le=100)


class TaxSettings(BaseModel):
    enabled: bool = False
    scheme: Literal['gst', 'custom'] = 'gst'
    system: Literal['gst', 'sales_tax', 'vat', 'custom'] | None = None
    rules: list[LabelledTaxRule] = Field(default_factory=list, max_length=10)
    cgst_rate: float = Field(default=0, ge=0, le=100)
    sgst_rate: float = Field(default=0, ge=0, le=100)
    igst_rate: float = Field(default=0, ge=0, le=100)

    @model_validator(mode="after")
    def exclusive_gst(self):
        if self.system and ((self.system == "gst") != (self.scheme == "gst")):
            raise ValueError("Tax system and calculation scheme must match")
        if self.scheme == 'custom' and (self.cgst_rate or self.sgst_rate or self.igst_rate):
            raise ValueError('Custom tax rules cannot be combined with GST rates')
        if self.enabled and self.scheme == 'custom' and not self.rules:
            raise ValueError('Add the applicable tax label and rate before enabling custom taxes')
        if self.igst_rate and (self.cgst_rate or self.sgst_rate):
            raise ValueError("Choose IGST or CGST/SGST, not both")
        return self


class BillingSettings(BaseModel):
    designStyle: Literal['template', 'sleek', 'minimal', 'business', 'creative'] = 'template'
    signature: InvoiceSignature = Field(default_factory=InvoiceSignature)
    taxChoicesConfirmed: dict[Literal["general", "hotel", "food"], bool] | None = None
    hotelNumbering: HotelNumbering | None = None
    orderNumbering: OrderNumbering | None = None
    revision: int = Field(default=0, ge=0)
    templates: dict[Literal["general", "hotel", "food"], str] = Field(default_factory=lambda: {kind: f"default:invoice-{kind}:light:v2" for kind in ("general", "hotel", "food")})
    taxes: dict[Literal["general", "hotel", "food"], TaxSettings] = Field(default_factory=lambda: {kind: TaxSettings() for kind in ("general", "hotel", "food")})
    gstin: str = Field(default="", max_length=30)
    logoMode: Literal["business", "custom", "none"] = "business"
    logoData: str = Field(default="", max_length=100_000)
    colorMode: Literal["template", "business", "custom"] = "business"
    paletteId: str = Field(default="", max_length=150)
    colors: dict[str, str] = Field(default_factory=dict)
    fontMode: Literal['template', 'business', 'custom'] = 'business'
    fontFamily: Literal['Arial', 'Georgia', 'Times New Roman', 'Verdana', 'Tahoma'] = 'Arial'

    @model_validator(mode="after")
    def complete(self):
        import re
        allowed = {"accent", "bg_surface", "bg_elevated", "text_primary", "text_secondary", "text_muted", "border", "bg_primary", "accent_hover", "border_light"}
        if any(key not in allowed or not re.fullmatch(r"#[0-9a-fA-F]{6}", value) for key, value in self.colors.items()):
            raise ValueError("Invoice colors must use supported tokens and six-digit hex values")
        if set(self.templates) != {"general", "hotel", "food"} or set(self.taxes) != {"general", "hotel", "food"}:
            raise ValueError("General, hotel and food settings are required")
        if self.logoMode == "custom":
            import base64, re
            if not re.fullmatch(r"data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+", self.logoData):
                raise ValueError("Upload a PNG, JPEG or WebP invoice logo")
            from PIL import Image
            from io import BytesIO
            try:
                raw = base64.b64decode(self.logoData.split(",", 1)[1], validate=True)
                with Image.open(BytesIO(raw)) as image:
                    if image.width > 4096 or image.height > 4096:
                        raise ValueError("Logo dimensions are too large")
                    image.verify()
            except Exception as error:
                raise ValueError("Invoice logo is not a valid image") from error
        return self


async def read_settings(database):
    row = await database["document_settings"].find_one({"_id": "billing"})
    safe = deepcopy(row or {})
    safe.pop("streamNumbering", None)  # Owned by the focused series endpoint.
    # A damaged historical optional image must not block financial operations.
    from app.services.brand_assets import embedded_image
    if safe.get('logoMode') == 'custom':
        normalized = embedded_image(safe.get('logoData'))
        safe.update(logoMode='custom' if normalized else 'none',logoData=normalized)
    try:
        InvoiceSignature.model_validate(safe.get('signature') or {})
    except ValueError:
        safe['signature'] = InvoiceSignature().model_dump()
    value = BillingSettings.model_validate(safe).model_dump()
    confirmed = (row or {}).get("taxChoicesConfirmed")
    value["taxChoicesConfirmed"] = {
        kind: confirmed.get(kind, False) if isinstance(confirmed, dict) else
        isinstance(((row or {}).get("taxes", {}).get(kind) or {}).get("enabled"), bool)
        for kind in ("general", "hotel", "food")
    }
    if value["hotelNumbering"]:
        for kind in ("gst", "regular"):
            counter = await database["hotel_invoice_counters"].find_one({"_id": f"{value['hotelNumbering']['fiscalYear']}:{kind}"})
            if counter: value["hotelNumbering"][kind]["lastIssued"] = max(value["hotelNumbering"][kind]["lastIssued"], counter.get("value", 0))
    from app.services.kalp_hotel.order_numbering import read as read_orders
    value['orderNumbering'] = await read_orders(database, value.get('orderNumbering'))
    return value


async def initialize_settings(database, actor_id):
    """Persist editable standard defaults once; preserve every existing override."""
    value = BillingSettings().model_dump()
    value.update(revision=1, taxChoicesConfirmed={kind: False for kind in ("general", "hotel", "food")},
                 updatedBy=actor_id, updatedAt=datetime.now(UTC))
    value["taxes"]["hotel"].update(enabled=True, cgst_rate=2.5, sgst_rate=2.5)
    value["hotelNumbering"] = {"fiscalYear":str(datetime.now(UTC).year), "gst":{"prefix":"HT-GST","lastIssued":0}, "regular":{"prefix":"HT","lastIssued":0}}
    value["taxChoicesConfirmed"]["hotel"] = True
    # New Hotel setup defaults to GST on; rates and GSTIN still require real input.
    # Existing overrides, numbering and tax choices must survive repeated setup.
    await database["document_settings"].update_one(
        {"_id": "billing"}, {"$setOnInsert": value}, upsert=True)
    return await read_settings(database)


async def resolve_invoice(database, template_id, kind):
    source = next((x for x in list_document_defaults() if x["id"] == template_id), None)
    if source is None and ObjectId.is_valid(template_id):
        source = await database["cms_proposal"].find_one({"_id": ObjectId(template_id)})
    if not source or source.get("type") != "type-main" or (source.get("meta") or {}).get("documentKind") != "invoice" or (source.get("data") or {}).get("invoice", {}).get("billing_kind", "general") != kind:
        raise HTTPException(422, "Select a matching invoice template from this business or the default library")
    return source


async def save_settings(database, payload, actor_id):
    from app.services.kalp_hotel.inventory_lock import inventory_lock
    current = await database["document_settings"].find_one({"_id":"billing"}) or {}
    if current.get("hotelNumbering") and payload.hotelNumbering is None:
        raise HTTPException(409, "Reload billing settings before saving configured invoice numbering.")
    if current.get("orderNumbering") and payload.orderNumbering is None:
        raise HTTPException(409, "Reload billing settings before saving configured order numbering.")
    if payload.hotelNumbering is not None or payload.orderNumbering is not None:
        async with inventory_lock(database.name):
            if payload.hotelNumbering is not None: await validate_setup(database, payload.hotelNumbering)
            if payload.orderNumbering is not None:
                from app.services.kalp_hotel.order_numbering import validate as validate_orders
                await validate_orders(database, payload.orderNumbering)
            return await _save_settings(database, payload, actor_id)
    return await _save_settings(database, payload, actor_id)


async def _save_settings(database, payload, actor_id):
    from pymongo.errors import DuplicateKeyError
    for kind, template_id in payload.templates.items():
        source = await resolve_invoice(database, template_id, kind)
        if payload.taxes[kind].scheme == 'custom' and payload.taxes[kind].enabled and template_id.startswith('default:') and not (template_id.endswith(':v4') or source.get('meta', {}).get('supportsLabelledTaxes')):
            raise HTTPException(422, 'Select a country-aware invoice template for labelled tax rules.')
    brand = await business_brand(database)
    country = brand['registrationCountry']
    current = await read_settings(database)
    if country and country != 'IN' and any(tax.enabled and tax.scheme == 'gst' and tax.model_dump() != current['taxes'][kind] for kind,tax in payload.taxes.items()):
        raise HTTPException(422, 'GST fields are only supported for an India-registered business. Configure labelled taxes for this registration country.')
    value = payload.model_dump()
    # Older Admin/Mobile clients do not know these additive presentation fields.
    # Omission preserves saved choices; an explicit Off/template still clears them.
    for key in ('designStyle', 'signature'):
        if key not in payload.model_fields_set:
            value[key] = deepcopy(current[key])
    if value["taxChoicesConfirmed"] is None:
        value["taxChoicesConfirmed"] = {
            kind: "enabled" in tax.model_fields_set for kind, tax in payload.taxes.items()
        }
    value.update(revision=payload.revision + 1, updatedBy=actor_id, updatedAt=datetime.now(UTC))
    try:
        if payload.revision == 0:
            await database["document_settings"].insert_one({"_id": "billing", **value})
        else:
            result = await database["document_settings"].update_one({"_id": "billing", "revision": payload.revision}, {"$set": value})
            if not result.matched_count:
                raise HTTPException(409, "Billing settings changed. Reload before saving.")
    except DuplicateKeyError as error:
        raise HTTPException(409, "Billing settings changed. Reload before saving.") from error
    return await read_settings(database)


async def business_brand(database, tenant_id=None):
    from app.services.brand_assets import business_document
    doc = await business_document(database,tenant_id)
    business = doc.get("business") or doc.get("payload", {}).get("business") or {}
    brand = business.get("brand") or {}
    experience = doc.get("experience") or doc.get("payload", {}).get("experience") or {}
    theme = (experience.get("public") or {}).get("theme") or {}
    palettes = theme.get("palettes") or []
    mapping = {"primary": "accent", "background": "bg_surface", "text": "text_primary", "mutedText": "text_secondary", "border": "border", "secondary": "accent_hover"}
    def colors_for(values):
        import re
        colors = {target: values[key] for key, target in mapping.items() if isinstance(values.get(key), str) and re.fullmatch(r"#[0-9a-fA-F]{6}", values[key])}
        if colors.get("bg_surface"):
            bg = colors["bg_surface"]
            channels = [int(bg[i:i+2],16) for i in (1,3,5)]
            colors.setdefault("text_primary", "#172033" if sum(channels)>384 else "#f1f5f9")
            def blend(foreground, weight):
                front=[int(foreground[i:i+2],16) for i in (1,3,5)]
                return "#" + "".join(f"{round(a*(1-weight)+b*weight):02x}" for a,b in zip(channels,front))
            colors["bg_primary"]=bg
            colors["bg_elevated"]=blend(colors.get("accent",colors["text_primary"]),0.06)
            colors.setdefault("text_secondary",blend(colors["text_primary"],0.8))
            colors["text_muted"]=colors["text_secondary"]
            colors.setdefault("border",blend(colors["text_primary"],0.2))
            colors["border_light"]=colors["border"]
        return colors
    palettes = [{"id": str(p.get("_id") or p.get("id") or i), "name": p.get("name") or f"Palette {i+1}", "isGlobal": bool(p.get("isGlobal")), "colors": colors_for(p.get("brand") or (p.get("colors") or {}).get("brand") or p.get("colors") or {})} for i, p in enumerate(palettes) if isinstance(p, dict)]
    if not palettes and theme.get("colors"):
        palettes = [{"id": "website", "name": "Website colors", "isGlobal": True, "colors": colors_for(theme["colors"])}]
    logos = (brand.get("brandSetting") or {}).get("logos") or brand.get("logos") or []
    logos = [x for x in logos if isinstance(x,dict)]
    logo = next((x for x in logos if x.get("isDefault") or x.get("isPrimary")), logos[0] if len(logos)==1 else {})
    typography = theme.get('typography') or {}
    fonts = typography.get('fontFamily') or typography.get('fontBody') or brand.get('fontFamily') or ''
    # Only bundled/system families; no arbitrary CSS or remote font URLs.
    supported_fonts = {'Arial', 'Georgia', 'Times New Roman', 'Verdana', 'Tahoma'}
    if not isinstance(fonts,str) or fonts not in supported_fonts: fonts = ''
    contact = business.get('contact') or {}
    legal = business.get('legal') or {}
    from app.services.business_profile import profile_country
    localization = doc.get('localization') or doc.get('payload', {}).get('localization') or {}
    return {"name": business.get("legalName") or business.get("name") or "", "logo": (brand.get("businessDna") or {}).get("logoUrl") or brand.get("logoUrl") or logo.get("url") or "", "palettes": palettes,
        'assetSelection': brand.get('assetSelection'),
        'fontFamily': fonts, 'registrationCountry': profile_country(business, localization),
        'currency': localization.get('defaultCurrency') or '', 'timezone': localization.get('timezone') or '',
        'taxId': legal.get('taxId') or legal.get('gstin') or '',
        'website': str(contact.get('website') or business.get('website') or ''),
        'tagline': str(business.get('tagline') or brand.get('tagline') or ''),
        'contact': {key: str(contact.get(key) or '') for key in ('email','phone','address','addressLine1','addressLine2','city','state','postalCode','country')}}


async def resolved_billing_profile(database, kind):
    """Canonical presentation/tax input for NEW snapshots, never issued documents."""
    settings = await read_settings(database)
    brand = await business_brand(database)
    tax = deepcopy(settings['taxes'][kind])
    country = brand['registrationCountry']
    if country and country != 'IN' and tax['enabled'] and tax['scheme'] == 'gst':
        raise HTTPException(409, 'Review country-specific invoice taxes in Settings before creating a new invoice.')
    return {'settings': settings, 'brand': brand, 'registrationCountry': country,
            'tax': tax, 'taxConfirmed': settings['taxChoicesConfirmed'].get(kind, False)}


async def apply_billing_defaults(database, data):
    data = deepcopy(data)
    if "invoice" in data:
        kind = data["invoice"].get("billing_kind", "general")
        profile = await resolved_billing_profile(database, kind)
        data["invoice"]["tax"] = profile['tax']
        data["invoice"]["tax_source"] = "business"
    else:
        # Shared presentation settings apply to every new document family.
        # Tax validation remains specific to invoices.
        brand = await business_brand(database)
        profile = {'settings': await read_settings(database), 'brand': brand,
                   'registrationCountry': brand['registrationCountry']}
    settings, brand = profile['settings'], profile['brand']
    data.setdefault('business', {})
    data['business'].update(website=brand['website'], tagline=brand['tagline'], current_year=datetime.now(UTC).year,
                            signature=deepcopy(settings['signature']))
    data["business"]["gstin"] = settings["gstin"] if profile['registrationCountry'] in ('', 'IN') else ''
    data['business'].update(registration_country=profile['registrationCountry'], tax_id=brand['taxId'] or settings['gstin'], tax_label='GSTIN' if profile['registrationCountry']=='IN' else 'Tax ID')
    data['business']['item_code_label'] = 'HSN/SAC' if profile['registrationCountry'] == 'IN' or (not profile['registrationCountry'] and settings['gstin']) else 'Item code'
    contact = brand['contact']
    data['business'].update(email=contact['email'], phone=contact['phone'], address_line1=contact['addressLine1'] or contact['address'], address_line2=', '.join(filter(None,[contact['addressLine2'],contact['city'],contact['state'],contact['postalCode'],profile['registrationCountry']])))
    data['business']['name'] = brand['name'] or ''
    from app.services.invoice_design_styles import design_colors
    data['theme'] = {**data.get('theme', {}), **design_colors(settings['designStyle'])}
    colors = settings["colors"] if settings["colorMode"] == "custom" else {}
    if settings["colorMode"] == "business":
        palettes = brand["palettes"]
        palette = next((p for p in palettes if p["id"] == settings["paletteId"]), None) if settings["paletteId"] else next((p for p in palettes if p["isGlobal"]), palettes[0] if palettes else None)
        colors = palette["colors"] if palette else {}
        if 'invoice' in data:
            # Website/app dark surfaces do not recolor a white invoice sheet.
            colors = {key:value for key,value in colors.items() if key in {'accent','accent_hover'}}
            # Near-white website accents disappear in totals/labels on paper.
            # Preserve the invoice template's readable accent in that case.
            import re
            background = data.get('theme',{}).get('bg_surface','#ffffff')
            def luminance(value):
                channels = [int(value[i:i+2],16)/255 for i in (1,3,5)]
                linear = [v/12.92 if v<=0.04045 else ((v+0.055)/1.055)**2.4 for v in channels]
                return sum(v*w for v,w in zip(linear,(0.2126,0.7152,0.0722)))
            if isinstance(background,str) and re.fullmatch(r'#[0-9a-fA-F]{6}',background):
                paper = luminance(background)
                colors = {key:value for key,value in colors.items()
                          if (max(luminance(value),paper)+0.05)/(min(luminance(value),paper)+0.05)>=4.5}
    data["theme"] = {**data.get("theme", {}), **colors}
    from app.services.brand_assets import invoice_logo
    background = data['theme'].get('bg_surface','#ffffff')
    import re
    dark = isinstance(background,str) and re.fullmatch(r'#[0-9a-fA-F]{6}',background) and sum(int(background[i:i+2],16) for i in (1,3,5)) < 384
    logo = await invoice_logo(database,brand,settings,background='dark' if dark else 'light')
    data['business']['logo_url'] = logo['image']
    data['business']['logo_source'] = {key:value for key,value in logo.items() if key!='image'}
    data['business']['logo_alt'] = brand['name'] or data['business'].get('name','')
    font = settings['fontFamily'] if settings['fontMode'] == 'custom' else brand['fontFamily'] if settings['fontMode'] == 'business' else ''
    if font: data['theme'].update(font_heading=f"{font}, serif" if font in ('Georgia','Times New Roman') else f"{font}, sans-serif", font_body=f"{font}, serif" if font in ('Georgia','Times New Roman') else f"{font}, sans-serif")
    return data
