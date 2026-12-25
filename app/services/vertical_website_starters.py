"""Editable presentation starters; canonical vertical activation stays separate."""
from app.services.business_allocations import VERTICALS
from app.services.built_in_verticals import built_in_vertical_definitions

FEATURES = {
    'catalogue': ('Catalogue and offerings', 'commerce.catalog'),
    'cart': ('Shopping bag', 'commerce.checkout'),
    'payments': ('Payments and checkout', 'commerce.checkout'),
    'enquiries': ('Enquiry forms', 'cms.forms'),
    'account': ('Customer accounts', 'commerce.customers'),
    'availability': ('Room availability and reservations', 'hotel.inventory'),
    'itineraries': ('Itineraries and departures', 'travel.packages'),
    'properties': ('Property listings', 'real_estate.properties.listings'),
    'projects': ('Projects', 'cms.projects'),
    'fleet': ('Vehicles', 'rental.fleet.vehicles'),
    'appointments': ('Appointments and scheduling', None),
}

# Presentation vocabulary only. Never infer activation or insert example inventory.
def _config(vertical, label, heading, listing, feature, action):
    return dict(name=label, label=label, verticals=[vertical], hero=heading,
                listing=listing, feature=feature, action=action)


CONFIG = {
    'commerce': _config('commerce', 'Commerce', 'Explore the collection', 'Products', 'account', 'Ask about a product'),
    'hotel': _config('hotel', 'Hotel', 'Plan your stay', 'Rooms', 'availability', 'Enquire about a stay'),
    'travel': _config('travel', 'Travel', 'Plan your journey', 'Trips', 'itineraries', 'Discuss your itinerary'),
    'professional-services': _config('portfolio', 'Professional services', 'How we can help', 'Services', 'appointments', 'Request a consultation'),
    'portfolio': _config('portfolio', 'Business Portfolio', 'Our work', 'Projects', 'projects', 'Discuss a project'),
    'rental': _config('rental', 'Rental', 'Find a vehicle', 'Fleet', 'fleet', 'Ask about dates'),
    'real-estate': _config('real_estate', 'Real Estate', 'Find a property', 'Properties', 'properties', 'Enquire about a property'),
}

def section(id, kind, title, body='', image='', items=None, label='Explore', href='/offers', eyebrow=''):
    return {'id':id,'type':kind,'enabled':True,'eyebrow':eyebrow,'title':title,'body':body,'image':image,'link':{'label':label,'href':href},'items':items or [],'references':None}

def item(id,title,body='',image='',price='',label='Learn more',href='/contact'):
    return {'id':id,'title':title,'body':body,'image':image,'price':price,'category':None,'distance':None,'link':{'label':label,'href':href}}


def page(identity, title, description, sections):
    return {'id': identity, 'slug': '/' if identity == 'home' else '/' + identity,
            'title': title, 'seoDescription': description, 'sections': sections}


def starter(key, *, name=None, listing=True, contact=True, items=None):
    cfg = CONFIG[key]
    name = (name or cfg['name'])[:80]
    label = cfg['listing']
    path = label.lower()
    action, destination = (cfg['action'], '/contact') if contact else ('Home', '/')
    hero = section('hero', 'hero', cfg['hero'], eyebrow=name,
                   label=label if listing else action, href='/'+path if listing else destination)
    pages = [page('home', name, cfg['hero'] + ' · ' + name, [hero])]
    if listing:
        grid = section(path, 'offerings', label, items=items, label=action, href=destination)
        grid['presentation'] = 'cards'
        pages.append(page(path, label, label + ' · ' + name, [grid]))
    if contact:
        form = section('enquiry', 'contact', cfg['action'], label='Home', href='/')
        pages.append(page('contact', 'Contact', cfg['action'] + ' · ' + name, [form]))
    return {
        'schemaVersion': 1, 'starterKey': key, 'themeRevisionId': 'select-a-theme',
        'contentReviewed': False,
        'brand': {'name': name, 'tagline': '', 'email': '', 'phone': '', 'address': ''},
        'navigation': [{'label': 'Home' if p['id'] == 'home' else p['title'], 'href': p['slug']} for p in pages],
        'footer': {'title': name, 'text': ''}, 'pages': pages,
        'features': {k: False for k in ['enquiries', cfg['feature']]},
    }


def starter_catalog(documents=None):
    definitions = {d.key: d.label for d in built_in_vertical_definitions()}
    entries = []
    for key, cfg in CONFIG.items():
        if documents is not None and key not in documents:
            continue
        doc = documents[key] if documents is not None else starter(key)
        # Real Estate is in the allocation catalogue, outside the built-in revision tuple.
        refs = [{'key': v, 'label': definitions.get(v) or VERTICALS[v]['label']} for v in cfg['verticals']]
        entries.append({'key': key, 'name': cfg['name'], 'label': cfg['label'],
                        'verticals': cfg['verticals'], 'document': doc, 'definitionReferences': refs,
                        'features': [{'key': k, 'label': FEATURES[k][0], 'contract': FEATURES[k][1]}
                                     for k in doc['features']]})
    return {'source': 'registered-presentation-starters', 'renderer': 'kalp-section-site/1',
            'definitionsActivated': False, 'items': entries}
