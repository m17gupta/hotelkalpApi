"""Guest-facing snapshot input for the existing Page revision workflow.

This projection is authenticated draft material, never a public live-data route.
Only approved/published Page snapshots belong in a customer website response.
"""
import hashlib
import json
from urllib.parse import quote, urlsplit
from app.services.kalp_hotel import hotel_settings, room_types


def public_image(url):
    if not isinstance(url,str):return False
    try:
        parsed=urlsplit(url)
        return parsed.scheme=='https' and bool(parsed.hostname) and not parsed.username
    except ValueError:return False


def project(property_id: str, profile: dict, types: list[dict]) -> dict:
    rooms=[]
    for row in sorted(types,key=lambda value:str(value.get('id',''))):
        if row.get('isTest') or row.get('sampleData'):continue
        rooms.append({
            'id':row['id'],'name':row.get('roomName',''),'capacity':row.get('maxOccupancy',1),
            'bedType':row.get('bedType',''),'view':row.get('view',''),
            'indicativeRate':row.get('basePrice',0),'currency':row.get('currency',''),
            'images':[url for url in row.get('images',[]) if public_image(url)],
        })
    data={
        'schemaVersion':'kalp.hospitality.listing/v1','businessId':property_id,'propertyId':None,'scopeModel':'hotel.business.v1',
        'name':profile.get('name',''),'description':profile.get('shortDescription',''),
        'city':profile.get('city',''),'country':profile.get('country',''),
        'checkInTime':profile.get('checkInTime',''),'checkOutTime':profile.get('checkOutTime',''),
        'timezone':profile.get('timezone',''),
        'policies':{key:profile.get(key,'') for key in ('cancellationPolicy','childPolicy','petPolicy')},
        'roomTypes':rooms,'pricingMode':'indicative; checkout requires a fresh server quote',
    }
    checksum='sha256:'+hashlib.sha256(json.dumps(data,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return {'businessId':property_id,'propertyId':None,'scopeModel':'hotel.business.v1','sourceChecksum':checksum,'published':False,
        'snapshot':{'title':data['name'] or 'Hotel stay','route_path':'/stay/'+quote(property_id,safe=''),
            'layout':'catalog','blocks':[{'id':'hotel-listing','type':'hospitality-listing','data':data}]}}


async def read(db_name: str, property_id: str) -> dict:
    profile=await hotel_settings.get_first(db_name) or {}
    types=await room_types.list_all(db_name)
    return project(property_id,profile,types)
