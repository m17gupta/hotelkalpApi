"""Bounded booking summaries for Admin lists; details are fetched when opened."""
import re
from fastapi import HTTPException
from app.services import travel_lifecycle as travel


def filters(query, status):
    if status not in {'all', *travel.TRANSITIONS}:
        raise HTTPException(422, 'Choose a supported booking status.')
    result = {} if status == 'all' else {'status': status}
    if query.strip():
        pattern = {'$regex': re.escape(query.strip()), '$options': 'i'}
        result['$or'] = [{field: pattern} for field in ('title', 'customer_snapshot.name', '_id', 'departure_date')]
    return result


async def read_page(name, limit, offset, query, status):
    collection = travel.database(name)['travel_bookings']
    match = filters(query, status)
    projection = {field: 1 for field in ('title','customer_id','departure_date','return_date','status','revision',
        'travelers_count','currency','total_amount_minor','customer_snapshot.name','customerCancellation.status')}
    rows = await collection.find(match, projection).sort([('updatedAt', -1), ('_id', 1)]).skip(offset).limit(limit).to_list(length=limit)
    total = await collection.count_documents(match)
    return {'items': [travel.public(row) for row in rows], 'total': total, 'limit': limit, 'offset': offset,
            'summary': True, 'searchFields': ['title','customer name','reference','departure date']}
