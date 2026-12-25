"""Tenant-local coupon policies with atomic revision and audit persistence."""
from datetime import UTC, datetime

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.services.kalp_hotel import mobile_operations as records


async def save(name, payload, actor):
    table = records.database(name)['business_coupons']
    key = 'coupon-' + payload['code']
    old = await table.find_one({'_id': key})
    fingerprint = records.fingerprint(payload)
    if old and old.get('mutationKey') == payload['requestKey']:
        if old.get('mutationHash') != fingerprint:
            raise HTTPException(409, 'This request key was used for different changes.')
        return records.public(old)
    if (old or {}).get('revision', 0) != payload['revision']:
        raise HTTPException(409, 'Coupon changed. Reload before saving.')
    if len((old or {}).get('audit', [])) >= 10000:
        raise HTTPException(409, 'Coupon audit retention requires administrator reconciliation.')
    now = datetime.now(UTC)
    value = {key: item for key, item in payload.items() if key not in {'requestKey', 'revision'}}
    value.update(revision=payload['revision'] + 1, updatedAt=now, updatedBy=actor,
                 mutationKey=payload['requestKey'], mutationHash=fingerprint)
    event = {'actor': actor, 'at': now, 'revision': value['revision'], 'requestKey': payload['requestKey']}
    try:
        if old:
            result = await table.update_one({'_id': key, 'revision': payload['revision']},
                                            {'$set': value, '$push': {'audit': event}})
            if not result.matched_count:
                raise HTTPException(409, 'Coupon changed. Reload before saving.')
        else:
            await table.insert_one({'_id': key, **value, 'createdAt': now, 'createdBy': actor, 'audit': [event]})
    except DuplicateKeyError:
        raise HTTPException(409, 'Coupon already exists. Reload before saving.') from None
    return records.public(await table.find_one({'_id': key}))
