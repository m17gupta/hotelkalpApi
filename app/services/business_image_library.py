"""Read-only union of registered media and current CMS image references.

Never imports remote files, scans guest records, or mutates the CMS. Pagination
is bounded by both returned images and source documents; URL identity lets the
client merge duplicates across batches without losing usage information.
"""
import base64
import hashlib
import json
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit, unquote

from fastapi import HTTPException

CMS_SOURCES = ('site_pages', 'pages', 'cms_header', 'cms_footer', 'cms_menus',
               'blogs', 'content_entries', 'cms_testimonials', 'cms_projects')
IMAGE_KEY = re.compile(r'image|thumbnail|cover|poster|avatar|logo|photo|gallery|background', re.I)
IMAGE_EXT = re.compile(r'\.(?:png|jpe?g|webp|gif|avif|svg|ico)(?:[?#]|$)', re.I)
SENSITIVE_KEY = re.compile(r'password|secret|credential|token|private|customer|guest|audit|history', re.I)
LABELS = {'media':'Uploaded image', 'site_pages':'Page', 'pages':'Page', 'cms_header':'Header',
          'cms_footer':'Footer', 'cms_menus':'Menu', 'blogs':'Blog', 'content_entries':'Content',
          'cms_testimonials':'Testimonial', 'cms_projects':'Project'}


def safe_reference(value):
    if not isinstance(value, str): return None
    value = value.strip()
    if not value or len(value)>4096 or any(ord(c)<32 for c in value) or '\\' in value: return None
    try:
        parsed = urlsplit(value)
        if parsed.username or parsed.password: return None
        if parsed.scheme:
            if parsed.scheme not in {'https','http'} or not parsed.hostname: return None
        elif not value.startswith('/') or value.startswith('//'): return None
        if re.search(r'/(?:private|guest-documents|customer-files)(?:/|$)', parsed.path, re.I): return None
    except ValueError: return None
    return value


class ImageHTML(HTMLParser):
    def __init__(self): super().__init__(); self.images=[]
    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag=='img':
            for key in ('src','data-src'):
                if attrs.get(key): self.images.append(attrs[key])
        if tag in {'img','source'} and attrs.get('srcset'):
            self.images.extend(part.strip().split(' ')[0] for part in attrs['srcset'].split(',') if part.strip())


def image_references(document):
    found={}; visited=0
    def add(value):
        reference=safe_reference(value)
        if reference: found.setdefault(reference,None)
    def visit(value, key='', image_context=False, depth=0):
        nonlocal visited
        visited+=1
        if visited>100000 or depth>40:
            raise HTTPException(422,'A CMS record is too large to list safely. Review its image content.')
        if isinstance(value,str):
            if image_context or IMAGE_KEY.search(key) or IMAGE_EXT.search(value): add(value)
            if '<img' in value.lower() or '<source' in value.lower():
                parser=ImageHTML(); parser.feed(value)
                for reference in parser.images: add(reference)
            if 'url(' in value.lower():
                for match in re.finditer(r'url\(\s*[\"\']?([^\"\')]+)[\"\']?\s*\)',value,re.I): add(match.group(1))
        elif isinstance(value,list):
            for child in value: visit(child,key,image_context,depth+1)
        elif isinstance(value,dict):
            if value.get('visibility')=='private' or value.get('category')=='customer': return
            typed = bool(IMAGE_KEY.search(str(value.get('type') or '')))
            for name,child in value.items():
                if SENSITIVE_KEY.search(name) or name in {'_id','id','createdBy','updatedBy'}: continue
                visit(child,name,image_context or typed or bool(IMAGE_KEY.search(name)),depth+1)
    visit(document)
    return list(found)


def display_text(value):
    if isinstance(value,dict): value=value.get('en') or next((v for v in value.values() if isinstance(v,str)), '')
    return re.sub('<[^>]+>','',str(value or ''))[:180]


def authority(tenant_id):
    return {'$and':[{'$or':[{key:{'$exists':False}},{key:str(tenant_id)}]} for key in ('tenantId','tenant_id','tenant.id')]}


async def read_library(db, session, *, cursor='', source='all', search='', limit=40):
    if not session.tenant_id or not session.tenant_db_name or session.tenant_id=='platform_control':
        raise HTTPException(403,'Select a business to view its library.')
    can_cms='publishing.pages.read' in (session.permissions or [])
    sources=(['media'] if source=='all' else [])+(list(CMS_SOURCES) if can_cms else [])
    scope=hashlib.sha256(json.dumps([str(session.tenant_id),session.tenant_db_name,sources,search,source]).encode()).hexdigest()
    position=offset=image_offset=0
    if cursor:
        try:
            state=json.loads(base64.urlsafe_b64decode(cursor.encode()))
            assert state['scope']==scope
            position,offset,image_offset=state['position'],state['offset'],state['image']
            assert all(type(v) is int and 0<=v<=1000000 for v in (position,offset,image_offset)) and position<len(sources)
        except Exception: raise HTTPException(422,'Library context changed. Refresh the library.') from None
    def next_cursor():
        if position>=len(sources): return None
        return base64.urlsafe_b64encode(json.dumps({'scope':scope,'position':position,'offset':offset,'image':image_offset}).encode()).decode()
    items={}; documents=0; buffered_source=None; buffered_offset=0; buffer=[]
    while position<len(sources) and documents<50 and len(items)<limit:
        collection=sources[position]
        query=authority(session.tenant_id)
        query['$and'] += [{'visibility':{'$ne':'private'}},{'category':{'$ne':'customer'}},{'deletedAt':{'$in':[None]}},{'isDeleted':{'$ne':True}}]
        if buffered_source!=collection or not buffered_offset<=offset<buffered_offset+len(buffer):
            buffered_source=collection; buffered_offset=offset
            buffer=await db[collection].find(query).sort('_id',1).skip(offset).limit(50-documents).to_list(length=50-documents)
        if not buffer: position+=1;offset=image_offset=0;continue
        document=buffer[offset-buffered_offset]; documents+=1
        payload=document.get('payload') if isinstance(document.get('payload'),dict) else document
        title=display_text(payload.get('title') or payload.get('name') or payload.get('slug') or payload.get('filename'))
        usage={'kind':LABELS[collection],'title':title or LABELS[collection], 'id':str(document['_id'])}
        if collection=='media':
            raw=document.get('url') or document.get('secure_url')
            references=[raw] if safe_reference(raw) and (IMAGE_EXT.search(raw) or str(document.get('type') or '').lower() in {'png','jpg','jpeg','webp','gif','avif','svg','ico','image'} or str(document.get('mimeType') or '').startswith('image/')) else []
        else:
            snapshots=[]
            if collection=='site_pages':
                for pointer in dict.fromkeys([document.get('currentRevisionId'),document.get('publishedRevisionId')]):
                    if not pointer: continue
                    revision=await db['cms_page_revisions'].find_one({'revisionId':pointer,**authority(session.tenant_id)})
                    if revision: snapshots.append(revision.get('snapshot') or {})
            references=image_references(snapshots if snapshots else payload)
        while image_offset<len(references) and len(items)<limit:
            url=references[image_offset];image_offset+=1
            filename=display_text(document.get('filename')) if collection=='media' else unquote(urlsplit(url).path.rsplit('/',1)[-1])[:180] or 'CMS image'
            if search and search.casefold() not in f'{filename} {title} {url}'.casefold(): continue
            identity=hashlib.sha256(url.encode()).hexdigest()
            entry=items.setdefault(identity,{'id':identity,'url':url,'filename':filename,'alt':display_text(document.get('alt') or document.get('altText')) if collection=='media' else '', 'assetId':str(document['_id']) if collection=='media' else None,'usedIn':[]})
            if collection!='media' and usage not in entry['usedIn']: entry['usedIn'].append(usage)
        if image_offset>=len(references): offset+=1;image_offset=0
    urls=[row['url'] for row in items.values()]
    private=await db['media'].find({'$and':[{'$or':[{'url':{'$in':urls}},{'secure_url':{'$in':urls}}]},{'$or':[{'visibility':'private'},{'category':'customer'}]}]},{'url':1,'secure_url':1}).to_list(length=len(urls)*2 or 1) if urls else []
    denied={url for row in private for url in (row.get('url'),row.get('secure_url')) if url}
    return {'items':[row for row in items.values() if row['url'] not in denied],'nextCursor':next_cursor(),'cmsIncluded':can_cms,'tenantId':str(session.tenant_id)}
