"""One configured floor catalog per property; exact legacy labels are retained."""
from fastapi import HTTPException
from app.repositories.kalp_hotel import catalog_state as store, rooms
from app.services.kalp_hotel.inventory_lock import inventory_lock


def floor_id(name, label):
    return store.identity(name, 'floor:' + label)


def entry(name, label, display_name='', source='configured'):
    return {'id': floor_id(name, label), 'label': label, 'displayName': display_name or label,
            'active': True, 'sortOrder': 0, 'source': source}


async def snapshot(name):
    state = await store.read(name, 'floors')
    labels = {row['label'] for row in state['items']}
    legacy = sorted({str(room.floor).strip() for room in await rooms.list_all(name)} - labels - {''})
    from app.services.kalp_hotel.business_features import enabled
    return {'enabled': await enabled(name, 'floors'), 'contractVersion': 'hotel.inventory.v1', 'revision': state['revision'],
            'items': sorted(state['items'], key=lambda row: (row['sortOrder'], row['label'])),
            'legacyLabels': legacy, 'reconciliationRequired': bool(legacy)}


async def create(name, payload, actor):
    from app.services.kalp_hotel.business_features import require_enabled
    await require_enabled(name, 'floors')
    async with inventory_lock(name):
        state = await store.read(name, 'floors')
        old = next((row for row in state['items'] if row['label'] == payload.label), None)
        desired = entry(name, payload.label, payload.display_name)
        if old:
            if old['displayName'] != desired['displayName']: raise HTTPException(409, 'This label already has a floor. Edit that floor instead.')
            return {'item': old, 'revision': state['revision']}
        if len(state['items']) >= 1000: raise HTTPException(422, 'Floor catalog supports at most 1,000 labels.')
        saved = await store.save(name, 'floors', state, state['items'] + [desired], actor, 'hotel.floor.created')
        return {'item': desired, 'revision': saved['revision']}


async def update(name, identity, payload, actor):
    from app.services.kalp_hotel.business_features import require_enabled
    await require_enabled(name, 'floors')
    async with inventory_lock(name):
        state = await store.read(name, 'floors')
        if state['revision'] != payload.revision: raise HTTPException(409, 'Floors changed. Reload before saving.')
        old = next((row for row in state['items'] if row['id'] == identity), None)
        if not old: raise HTTPException(404, 'Floor not found in this business.')
        updated = old | {'displayName': payload.display_name, 'active': payload.active, 'sortOrder': payload.sort_order}
        saved = await store.save(name, 'floors', state, [updated if row['id'] == identity else row for row in state['items']], actor, 'hotel.floor.updated')
        return {'item': updated, 'revision': saved['revision']}


async def reconcile(name, revision, actor):
    async with inventory_lock(name):
        state = await store.read(name, 'floors')
        if state['revision'] != revision: raise HTTPException(409, 'Floors changed. Reload before reconciling.')
        labels = {row['label'] for row in state['items']}
        missing = sorted({str(row.floor).strip() for row in await rooms.list_all(name)} - labels - {''})
        if len(labels) + len(missing) > 1000: raise HTTPException(422, 'Reconcile floor labels before exceeding the catalog limit.')
        if missing:
            await store.save(name, 'floors', state, state['items'] + [entry(name, label, source='legacy') for label in missing], actor, 'hotel.floors.reconciled')
    return await snapshot(name)


async def resolve(name, data, existing=None, *, enroll=False, actor=None):
    """Caller holds inventory lock for enrollment. Reads/previews never persist."""
    if not {'floor', 'floor_id'} & data.keys(): return
    state = await store.read(name, 'floors')
    selected = next((row for row in state['items'] if row['id'] == data.get('floor_id')), None) if data.get('floor_id') else None
    label = str(data.get('floor', '')).strip()
    if data.get('floor_id'):
        if not selected: raise HTTPException(422, 'Select a configured floor in this business.')
        if label and label != selected['label']: raise HTTPException(422, 'Floor ID and label do not match.')
        label = selected['label']
    else:
        selected = next((row for row in state['items'] if row['label'] == label), None)
    if selected and not selected['active'] and (not existing or str(existing.floor).strip() != label):
        raise HTTPException(422, 'This floor is inactive. Choose an active floor.')
    if label and not selected:
        if len(label) > 80: raise HTTPException(422, 'Floor labels support at most 80 characters.')
        if not enroll: raise HTTPException(422, 'Create or reconcile this floor before selecting it.')
        if len(state['items']) >= 1000: raise HTTPException(422, 'Floor catalog limit reached.')
        selected = entry(name, label, source='legacy-room-write')
        await store.save(name, 'floors', state, state['items'] + [selected], actor, 'hotel.floor.compatibility-enrolled')
    data.update(floor=label, floor_id=selected['id'] if selected else None)
