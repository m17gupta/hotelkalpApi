"""Discover business locations from saved travel data, without invented geography."""
import asyncio
import hashlib
from app.db import mongo
from app.core.config import get_settings

def location_key(name):
    return ' '.join(str(name or '').split()).casefold()

async def sync_location_usage(database_name):
    db=mongo.get_runtime_motor_database(get_settings(),database_name=database_name)
    locations, packages = await asyncio.gather(
        db['travel_locations'].find({}, {'_id': 1, 'name': 1}).to_list(length=5000),
        db['travel_packages'].find(
            {}, {'_id': 1, 'destination_city': 1, 'itinerary_days.city': 1, 'itinerary_days.location_id': 1}
        ).to_list(length=5000),
    )
    by_name={}
    for row in locations:
        by_name.setdefault(location_key(row.get('name')),[]).append(row)
    usage={}
    for package in packages:
        package_id=str(package['_id'])
        places=[(package.get('destination_city'),None)] + [(day.get('city'),day) for day in package.get('itinerary_days') or []]
        for raw_name,day in places:
            name=' '.join(str(raw_name or '').split())
            if not name: continue
            key=location_key(name)
            matches=by_name.get(key,[])
            explicit=next((row for row in locations if day and str(row['_id'])==day.get('location_id')),None)
            row=explicit or (matches[0] if len(matches)==1 else None)
            if row is None:
                identity='itinerary-place:'+hashlib.sha256(key.encode()).hexdigest()[:20]
                row={'_id':identity,'name':name,'location_type':'place','country_code':'','parent_id':None,'description':'','enabled':True,'discovered_from':'saved itinerary or package'}
                await db['travel_locations'].update_one({'_id':identity},{'$setOnInsert':row},upsert=True)
                by_name.setdefault(key,[]).append(row);locations.append(row)
            identity=str(row['_id'])
            entry=usage.setdefault(identity,{'packages':set(),'days':0})
            entry['packages'].add(package_id)
            if day is not None: entry['days']+=1
    for row in locations:
        entry=usage.get(str(row['_id']),{'packages':set(),'days':0})
        await db['travel_locations'].update_one({'_id':row['_id']},{'$set':{'package_usage_count':len(entry['packages']),'day_usage_count':entry['days']}})
    return {'locations':len(locations),'packages':len(packages),'used_locations':len(usage)}
