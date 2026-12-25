"""Shared presentation semantics, using the existing KCP registry and presets.

Definitions describe data. Runtime artifacts and publication pins are deliberately
not manufactured by this portable-draft adapter.
"""
from app.schemas.kcp import ComponentDefinition, ComponentPreset, OptionPreset
from app.schemas.vertical_website import WebsiteSection, WebsiteBrand, WebsiteFooter, WebsiteLink
from app.services.kcp_canonical import canonical_checksum
from app.services.kcp_persistence import KcpPersistenceService
from app.services.theme_creator import CONTRACT, fail

VERSION = '1.0.0'
KINDS = ['header', 'footer', 'hero', 'offerings', 'features', 'story', 'gallery', 'faq', 'contact', 'cta', 'commerce']


def signed(model, value):
    record = model.model_validate({**value, 'checksum': 'sha256:' + '0' * 64})
    return record.model_copy(update={'checksum': canonical_checksum(record)})


def definitions():
    for kind in KINDS:
        schema = WebsiteSection.model_json_schema()
        if kind == 'header':
            schema = {'type':'object','properties':{'brand':WebsiteBrand.model_json_schema(), 'navigation':{'type':'array','items':WebsiteLink.model_json_schema(),'maxItems':8}},'required':['brand','navigation'],'additionalProperties':False}
        elif kind == 'footer':
            schema = WebsiteFooter.model_json_schema()
        else:
            schema['properties']['type'] = {'const': kind}
        variants = CONTRACT['tokens']['appearance'].get(kind, {}).get('values', ['default'])
        yield signed(ComponentDefinition, {'definitionId':f'atelier.{kind}:{VERSION}', 'key':f'atelier.{kind}', 'version':VERSION,
            'requiredBoundary':'universal', 'allowedPageTypes':['website'], 'verticals':['cms','commerce','hotel','travel'],
            'variants':variants, 'contentSchema':schema, 'propsSchema':{'type':'object','properties':{},'additionalProperties':False},
            'controls':[{'kind':'content','label':kind.title()}],
            'accessibility':{'reducedMotion':'respect-system-preference','links':'editable-label-and-safe-destination','headingOrder':'page-title-then-section-titles'}})


def presets():
    for kind in ['hero', 'header', 'footer']:
        for variant in CONTRACT['tokens']['appearance'][kind]['values']:
            yield signed(ComponentPreset, {'presetId':f'atelier.{kind}.{variant}:{VERSION}', 'component':{'key':f'atelier.{kind}','version':VERSION}, 'scope':'platform','configuration':{'variant':variant}})
    for variant in CONTRACT['tokens']['appearance']['motionStyle']['values']:
        yield signed(OptionPreset, {'optionPresetId':f'atelier.motion.{variant}:{VERSION}', 'compatibleFields':['appearance.motionStyle'], 'scope':'platform', 'values':{'motionStyle':variant}})


def seed_components(control, tenant, tenant_id):
    """Called only by the explicitly isolated development operator launcher."""
    from app.repositories.kcp import ensure_kcp_control_indexes
    ensure_kcp_control_indexes(control)
    registry = KcpPersistenceService(control, tenant, tenant_id=tenant_id)
    for definition in definitions():
        registry.put_component_definition(definition)
    for preset in presets():
        registry.put_preset(preset)


def component_catalog(control):
    rows = []
    for definition in definitions():
        stored = control['kcp_component_definitions'].find_one({'recordType':'ComponentDefinition','recordId':definition.definitionId})
        rows.append({'key':definition.key,'version':definition.version,'checksum':definition.checksum,'variants':definition.variants,
                     'registered':bool(stored and stored['checksum'] == definition.checksum)})
    choices = []
    for preset in presets():
        data = preset.model_dump(mode='json')
        identifier = data.get('presetId', data.get('optionPresetId'))
        stored = control['kcp_presets'].find_one({'recordId':identifier})
        choices.append({**data,'registered':bool(stored and stored['checksum'] == preset.checksum)})
    return {'components':rows, 'presets':choices, 'runtimeStatus':'local-preview-only', 'publicationReady':False}


def references(control, tokens):
    catalog = component_catalog(control)
    if not all(row['registered'] for row in catalog['components'] + catalog['presets']):
        fail('The shared presentation component definitions and presets must be registered before saving a website.', 409)
    appearance = tokens['appearance']
    ids = [f'atelier.{kind}.{appearance[kind]}:{VERSION}' for kind in ['hero','header','footer']]
    ids.append(f'atelier.motion.{appearance["motionStyle"]}:{VERSION}')
    return {'definitions':[{k:r[k] for k in ['key','version','checksum']} for r in catalog['components']],
            'presets':[{k:v for k,v in r.items() if k != 'registered'} for r in catalog['presets'] if r.get('presetId',r.get('optionPresetId')) in ids],
            'runtimeStatus':catalog['runtimeStatus']}
