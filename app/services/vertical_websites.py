"""Tenant portable website drafts in Template Library, separate from themes."""
from copy import deepcopy
from datetime import UTC, datetime
import hashlib
import json
import re
from urllib.parse import parse_qsl, urlsplit
from pymongo.errors import DuplicateKeyError
from app.repositories.template_library import TEMPLATES, REVISIONS
from app.schemas.vertical_website import VerticalWebsiteDocument
from app.services.kcp_canonical import canonical_checksum
from app.services.theme_creator import scope, fail, bounded, safe_url, validate_tokens, CONTRACT
from app.services.theme_creator_library import visible
from app.services.theme_components import references
from app.services.vertical_website_starters import CONFIG, FEATURES
from app.core.google_maps_url import google_maps_url


def validate_url(url, image=False):
    try:
        safe_url(url, image=image)
        parts = urlsplit(url)
        private = {"token", "access_token", "refresh_token", "signature", "x-amz-signature",
                   "x-goog-signature", "api_key", "api-key", "apikey", "sig"}
        if any(key.lower() in private for source in (parts.query, parts.fragment)
               for key, _ in parse_qsl(source, keep_blank_values=True)):
            fail("Choose a permanent link without credentials.")
    except ValueError:
        fail("Use a valid website link.")


def validate_website(value):
    doc = VerticalWebsiteDocument.model_validate(value).model_dump(mode='json')
    # Preserve the wire representation and checksum of older documents.
    for page in doc['pages']:
        for section in page['sections']:
            if section['presentation'] is None:
                section.pop('presentation')
            for block in [section, *section['items']]:
                if block['mediaId'] is None:
                    block.pop('mediaId')
    if len(json.dumps(doc).encode()) > 500_000:
        fail('Website content must be smaller than 500 KB.')
    bounded(doc)
    def unique(values, label):
        if len(values) != len(set(values)):
            fail(f'{label} must be unique.')
    unique([p['id'] for p in doc['pages']], 'Page IDs')
    paths = [p['slug'] for p in doc['pages']]
    unique(paths, 'Page paths')
    if '/' not in paths:
        fail('Keep a home page at /.')
    def link(value):
        validate_url(value['href'])
        if not value['label'].strip() or not value['href']:
            fail('Links need visible text and a destination.')
        path = value['href'].split('#')[0].split('?')[0]
        if path.startswith('/') and path not in paths:
            fail('Internal links must point to a page in this website.')
    for value in doc['navigation']:
        link(value)
    for page in doc['pages']:
        unique([s['id'] for s in page['sections']], 'Section IDs within a page')
        for section in page['sections']:
            if (section.get('references') or {}).get('formId') and section['type'] != 'contact':
                fail('Form references belong to contact sections.')
            link(section['link'])
            validate_url(section['image'], image=True)
            unique([i['id'] for i in section['items']], 'Item IDs within a section')
            for item in section['items']:
                if section['type'] == 'nearby':
                    validate_url(item['link']['href'])
                    try:
                        google_maps_url(item['link']['href'])
                    except ValueError as exc:
                        fail(str(exc))
                    if item['link']['href'] and not item['link']['label'].strip():
                        fail('Map links need visible text.')
                else:
                    link(item['link'])
                validate_url(item['image'], image=True)
    allowed = {'enquiries', CONFIG[doc['starterKey']]['feature']}
    # Existing packages can contain dormant Commerce options on these starters.
    if doc['starterKey'] in {'hotel','travel','commerce','professional-services'}:
        allowed.update({'catalogue','cart','payments'})
    if not set(doc['features']) <= allowed:
        fail('This starter does not support the requested feature.')
    return doc


class VerticalWebsiteService:
    def __init__(self, control, session):
        self.control, self.session, self.tenant_id = control, session, scope(session)

    def identity(self, site_id):
        if not re.fullmatch(r'[a-z][a-z0-9-]{2,63}', site_id):
            fail('Use a website ID with 3–64 lowercase letters, digits or hyphens.')
        return {'key':f'vertical-website.{site_id}','authorityScope':'tenant','tenantId':self.tenant_id,'artifactType':'website_package'}

    def theme(self, revision_id):
        revision = self.control[REVISIONS].find_one({'revisionId':revision_id,'payload.kind':'kalp.theme-package'})
        asset = self.control[TEMPLATES].find_one({'templateId':revision['templateId'],**visible(self.session)}) if revision else None
        if not asset or revision['status'] not in ({'approved'} if asset['authorityScope'] == 'platform' else {'draft','review','approved'}):
            fail('Choose a theme available to this business.', 404)
        if revision['payload'].get('renderer') not in CONTRACT['rendererAliases']:
            fail('This theme needs a compatible presentation adapter.')
        validate_tokens(revision['payload']['tokens'])
        return revision['payload']

    def read(self, site_id, revision_id=None):
        asset = self.control[TEMPLATES].find_one(self.identity(site_id))
        row = self.control[REVISIONS].find_one({'templateId':asset['templateId'],'revisionId':revision_id or asset.get('latestRevisionId'),'payload.kind':'kalp.vertical-site-package'}) if asset else None
        if not row:
            fail('Website revision not found in this business.', 404)
        return {'businessId':self.tenant_id,'siteId':site_id,'revisionId':row['revisionId'],'savedAt':row['createdAt'].isoformat(),'checksum':row['checksum'],'package':row['payload']}

    def list(self):
        result = []
        for asset in self.control[TEMPLATES].find({'authorityScope':'tenant','tenantId':self.tenant_id,'artifactType':'website_package','tags':'vertical-website'}).sort('updatedAt',-1).limit(100):
            if asset.get('latestRevisionId'):
                result.append(self.read(asset['key'].removeprefix('vertical-website.')))
        return {'businessId':self.tenant_id,'items':result}

    def save(self, site_id, value, expected, request_key):
        document = validate_website(value)
        theme = self.theme(document['themeRevisionId'])
        components = references(self.control, theme['tokens'])
        readiness = {'publishable':False,'stage':'design-draft','blockers':['Register and verify the shared renderer artifact and KCP release pins.', 'Connect the business data and enabled feature APIs.', 'Verify domain, media rights and publication approval.']}
        if not document['contentReviewed']:
            readiness['blockers'].insert(0,'Review sample content, business details and policies.')
        readiness['features'] = [{'key':k,'label':FEATURES[k][0],'contract':FEATURES[k][1],'status':'calibration-required' if FEATURES[k][1] else 'adapter-required'} for k,v in document['features'].items() if v]
        payload = {'kind':'kalp.vertical-site-package','schemaVersion':1,'renderer':'kalp-section-site/1','document':document,
                   'theme':theme,'sharedComponents':components,'verticals':CONFIG[document['starterKey']]['verticals'],'readiness':readiness}
        if expected:
            parent = self.read(site_id, expected)['package']
            if parent['document']['starterKey'] != document['starterKey']:
                fail('Keep the original starter when editing a saved website.', 409)
            payload['verticals'] = parent['verticals']
        checksum = canonical_checksum(payload)
        digest = hashlib.sha256(f'vertical-website:{self.tenant_id}:{site_id}:{request_key}'.encode()).hexdigest()
        revision_id = f'tplrev_{digest}'
        identity = self.identity(site_id)
        existing = self.control[REVISIONS].find_one({'revisionId':revision_id})
        if existing:
            if existing['checksum'] != checksum or existing['expectedParentRevision'] != expected:
                fail('Request key was used for different website content.',409)
            asset = self.control[TEMPLATES].find_one(identity)
            if asset and asset.get('latestRevisionId') == revision_id:
                return self.read(site_id,revision_id)
        asset = self.control[TEMPLATES].find_one(identity)
        if (asset or {}).get('latestRevisionId') != expected:
            fail('This website changed elsewhere. Load its latest revision before saving.',409)
        now = datetime.now(UTC)
        if not asset:
            asset = {**identity,'templateId':'tpl_'+hashlib.sha256(f'vertical-website:{self.tenant_id}:{site_id}'.encode()).hexdigest(),
                'name':document['brand']['name'],'summary':'Editable website draft; feature calibration required.', 'category':'website','tags':['vertical-website'],
                'keywords':[],'verticals':payload['verticals'],'visibility':'tenant','customizationScope':'full','latestRevisionId':None,'latestVersion':None,'latestStatus':'draft','createdAt':now,'createdBy':self.session.user_id}
            try:
                self.control[TEMPLATES].insert_one(deepcopy(asset))
            except DuplicateKeyError:
                fail('Another editor created this website. Load the current revision.',409)
        revision = {'templateId':asset['templateId'],'revisionId':revision_id,'version':f'0.1.0-{digest[:20]}','status':'draft','changeSummary':'Editable website draft',
                    'payload':payload,'checksum':checksum,'kcpRelease':None,'preview':{'renderer':payload['renderer'],'publishable':False},'createdAt':now,'createdBy':self.session.user_id,'expectedParentRevision':expected}
        try:
            self.control[REVISIONS].update_one({'revisionId':revision_id},{'$setOnInsert':revision},upsert=True)
        except DuplicateKeyError:
            pass
        stored = self.control[REVISIONS].find_one({'revisionId':revision_id})
        if stored['checksum'] != checksum or stored['expectedParentRevision'] != expected:
            fail('Conflicting website revision.',409)
        result = self.control[TEMPLATES].update_one({**identity,'latestRevisionId':expected},{'$set':{'latestRevisionId':revision_id,'latestVersion':revision['version'],'latestStatus':'draft','updatedAt':now,'name':document['brand']['name']}})
        if not result.matched_count and self.read(site_id)['revisionId'] != revision_id:
            fail('Another save won. Your current edits are still available.',409)
        return self.read(site_id,revision_id)
