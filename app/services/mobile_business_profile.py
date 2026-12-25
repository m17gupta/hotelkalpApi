"""Versioned edits of incomplete profiles; no invented contact or locale data."""
from copy import deepcopy
from typing import Literal
from datetime import UTC, datetime
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from app.services.business_profile import COUNTRIES, CURRENCIES, validate_timezone
import re


class BusinessProfilePatch(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    version: int | None = Field(default=None, ge=1)
    initialize: bool = False
    name: str | None = Field(default=None, min_length=2, max_length=255)
    legalName: str | None = Field(default=None, max_length=255)
    registrationCountry: str | None = Field(default=None, max_length=2)
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=60)
    description: str | None = Field(default=None, max_length=1200)
    website: str | None = Field(default=None, max_length=1500)
    googleMapsUrl: str | None = Field(default=None, max_length=1500)
    addressLine1: str | None = Field(default=None, max_length=255)
    addressLine2: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, max_length=120)
    postalCode: str | None = Field(default=None, max_length=30)
    taxId: str | None = Field(default=None, max_length=80)
    defaultCurrency: str | None = Field(default=None, max_length=3)
    timezone: str | None = Field(default=None, max_length=100)
    dateFormat: Literal["DD/MM/YYYY", "MM/DD/YYYY", "YYYY-MM-DD", "DD MMM YYYY"] | None = None

    @field_validator('name', 'legalName', 'registrationCountry', 'email', 'phone', 'addressLine1',
                     'addressLine2', 'city', 'state', 'postalCode', 'taxId', 'defaultCurrency', 'timezone', 'dateFormat', 'description', 'website', 'googleMapsUrl', mode='before')
    @classmethod
    def supplied_text(cls, value):
        if not isinstance(value, str):
            raise ValueError('Provide a text value; use an empty string to clear an optional field.')
        return value

    @field_validator('legalName', 'phone', 'addressLine1')
    @classmethod
    def text_length(cls, value, info):
        minimum = 5 if info.field_name == 'phone' else 2
        if value and len(value) < minimum:
            raise ValueError(f'Enter at least {minimum} characters or leave this field empty.')
        return value

    @field_validator('email')
    @classmethod
    def email_value(cls, value):
        if value and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value):
            raise ValueError('Enter a valid business contact email.')
        return value

    @field_validator('website', 'googleMapsUrl')
    @classmethod
    def public_link(cls, value, info):
        from app.services.business_presence import maps_url, public_url
        if value and not (maps_url(value) if info.field_name == 'googleMapsUrl' else public_url(value)):
            raise ValueError('Use a valid Google Maps HTTPS link.' if info.field_name == 'googleMapsUrl' else 'Use a public HTTPS website link.')
        return value

    @field_validator('registrationCountry', 'defaultCurrency', 'timezone')
    @classmethod
    def locale_value(cls, value, info):
        if value:
            if info.field_name == 'registrationCountry' and value not in COUNTRIES:
                raise ValueError('Choose a supported country.')
            if info.field_name == 'defaultCurrency' and value not in CURRENCIES:
                raise ValueError('Choose a supported currency.')
            if info.field_name == 'timezone':
                validate_timezone(value)
        return value


def patch_profile(db, tenant, actor_id, payload: BusinessProfilePatch):
    tenant_id = str(tenant.id)
    collection = db['business_blueprints_v2']
    current = collection.find_one({'tenant.id': tenant_id})
    before = deepcopy(current)
    fields = payload.model_dump(exclude_unset=True, exclude={'version', 'initialize'})
    if not fields:
        raise HTTPException(422, 'Change at least one profile field before saving.')
    now = datetime.now(UTC)
    if not current:
        if payload.version is not None or not payload.initialize:
            raise HTTPException(409, 'Reload the business profile before its first save.')
        if collection.find_one({}, {'_id': 1}):
            raise HTTPException(409, 'An existing business profile needs its tenant identity reconciled before saving.')
        vertical = getattr(tenant, 'vertical_packs', None) or getattr(tenant, 'business_type', None) or ''
        packs = ['commerce' if p.strip() in ('ecommerce', 'e-commerce') else p.strip() for p in str(vertical).split(',') if p.strip()]
        current = {'tenant': {'id': tenant_id, 'slug': tenant.slug},
                   'business': {'name': tenant.display_name}, 'platform': {'packs': packs}, 'localization': {}}
        current['_id'] = f'business:{tenant_id}'
        current['metadata'] = {**current.get('metadata', {}), 'schemaVersion': '2.0.0', 'blueprintVersion': 1, 'status': 'incomplete'}
    elif payload.initialize or payload.version is None or (current.get('metadata') or {}).get('blueprintVersion') != payload.version:
        raise HTTPException(409, 'Business details changed. Reload the latest details and review your edits before saving.')

    business = deepcopy(current.get('business') or {})
    locale = deepcopy(current.get('localization') or {})
    for key in ('name', 'legalName'):
        if key in fields:
            business[key] = fields[key]
    contact = deepcopy(business.get('contact') or {})
    if 'description' in fields:
        business['description'] = fields['description']
    contact_fields = ('email', 'phone', 'website', 'googleMapsUrl', 'addressLine1', 'addressLine2', 'city', 'state', 'postalCode')
    for key in contact_fields:
        if key in fields:
            contact[key] = fields[key]
    if 'registrationCountry' in fields:
        contact['country'] = fields['registrationCountry']
        locale['country'] = fields['registrationCountry']
    if any(key in fields for key in contact_fields) or 'registrationCountry' in fields:
        if any(key in fields for key in ('addressLine1', 'addressLine2', 'city', 'state', 'postalCode', 'registrationCountry')):
            if not contact.get('addressLine1') and contact.get('address') and 'addressLine1' not in fields:
                contact['addressLine1'] = contact['address']
            contact['address'] = ', '.join(str(contact.get(key) or '') for key in ('addressLine1', 'addressLine2', 'city', 'state', 'postalCode', 'country') if contact.get(key))
        business['contact'] = contact
    if 'registrationCountry' in fields or 'taxId' in fields:
        legal = deepcopy(business.get('legal') or {})
        for key in ('registrationCountry', 'taxId'):
            if key in fields:
                legal[key] = fields[key]
        business['legal'] = legal
    for key in ('defaultCurrency', 'timezone', 'dateFormat'):
        if key in fields:
            locale[key] = fields[key]
    if not str(business.get('name') or '').strip():
        raise HTTPException(422, 'Enter a business display name.')
    current.update(business=business, localization=locale)
    current['audit'] = {**current.get('audit', {}), 'updatedAt': now, 'updatedBy': str(actor_id)}
    if before is None:
        collection.create_index('tenant.id', unique=True, name='uq_blueprint_v2_tenant')
        try:
            collection.insert_one(current)
        except DuplicateKeyError as error:
            raise HTTPException(409, 'Business details changed. Reload before saving.') from error
        saved = current
    else:
        saved = collection.find_one_and_update({'tenant.id': tenant_id, 'metadata.blueprintVersion': payload.version},
            {'$set': {'business': business, 'localization': locale, 'audit': current['audit'], 'metadata.blueprintVersion': payload.version + 1}}, return_document=ReturnDocument.AFTER)
        if not saved:
            raise HTTPException(409, 'Business details changed. Reload before saving.')
        db['business_blueprint_history'].insert_one({**{key:value for key,value in before.items() if key != '_id'}, 'recordedAt':now,'recordedBy':str(actor_id)})
    db['business_audit_events'].insert_one({'tenantId':tenant_id,'actorId':str(actor_id),
        'action':'business.profile.initialized' if before is None else 'business.profile.updated',
        'section':'business','changedFields':sorted(fields),'fromVersion':payload.version,
        'toVersion':saved['metadata']['blueprintVersion'],'createdAt':now})
    return {'saved':True,'version':saved['metadata']['blueprintVersion'],'name':business['name']}
