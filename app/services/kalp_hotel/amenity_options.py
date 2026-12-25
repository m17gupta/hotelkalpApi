"""Shared selectable amenities, preserving Admin's existing name-valued selections."""
from fastapi import HTTPException
from app.repositories.kalp_hotel import amenities
from app.services.kalp_hotel import hotel_settings

STANDARD = ['Room Service','Refrigerator','Power Backup','Elevator / Lift','Housekeeping','Air Conditioning','Wi-Fi (Free)','Express Check-out','Geyser','24hr Service','Hairdryer','Jacuzzi','Bathtub','Sofa','Minibar','Work Desk','Coffee Machine','Iron / Ironing Board','Mineral Water','Toiletries','Gym','Swimming Pool','Spa','Steam & Sauna','Yoga Room','Business Centre','Conference Room','Printer','Banquet Hall','CCTV','Security Guard','Fire Extinguishers','Safe Deposit Box','Restaurant (On-site)','Bar & Lounge','24h Room Dining','Rooftop Dining','Poolside Snacks','Airport Transfer','Valet Parking','Electric Car Charging','Bicycle Rental']


ROOM = {'Room Service','Refrigerator','Air Conditioning','Wi-Fi (Free)','Geyser','Hairdryer','Jacuzzi','Bathtub','Sofa','Minibar','Work Desk','Coffee Machine','Iron / Ironing Board','Mineral Water','Toiletries','Safe Deposit Box'}
HOTEL = (set(STANDARD)-ROOM)|{'Wi-Fi (Free)','Air Conditioning'}


async def selection(name, kind='hotel'):
    settings=await hotel_settings.get_first(name) or {}
    prefix='room' if kind=='room' else ''
    return {'selected':settings.get('roomAmenityIds' if prefix else 'amenityIds',[]) or [],
            'revision':settings.get('roomAmenitiesRevision' if prefix else 'amenitiesRevision',0)}


async def options(name, kind=None, active_only=False):
    labels=ROOM if kind=='room' else HOTEL if kind=='hotel' else set(STANDARD)
    rows={label:{'value':label,'label':label,'aliases':[]} for label in STANDARD if label in labels}
    for item in await amenities.list_all(name):
        label=item.name.strip()
        if label and (not kind or label not in STANDARD or label in labels):
            row=rows.setdefault(label,{'value':label,'label':label,'aliases':[]})
            row['aliases'].append(str(item.id))
    result=list(rows.values())
    if active_only:
        selected=set((await selection(name,kind or 'hotel'))['selected'])
        result=[row for row in result if selected.intersection([row['value'],*row['aliases']])]
    return result


async def validate(name, selected, previous=(), *, kind=None, active_only=False):
    if len(selected)>250 or len(set(selected))!=len(selected) or any(not isinstance(v,str) or not v.strip() or len(v)>200 for v in selected):
        raise HTTPException(422,'Select valid amenities without duplicates.')
    if not selected:
        return selected
    allowed=set(previous)
    for row in await options(name,kind,active_only):allowed.update([row['value'],*row['aliases']])
    if not set(selected).issubset(allowed):raise HTTPException(422,'Choose amenities from this business’s available list.')
    return selected
