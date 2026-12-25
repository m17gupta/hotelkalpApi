"""Read projection for Hotel Canvas. Physical legacy storage stays authoritative.

Only whitelisted columns leave this adapter. Pilot examples live separately from
production inventory and are never counted as operational bookings/revenue.
"""
from datetime import UTC, datetime
from app.core.config import get_settings
from app.db.hotel_scope import get_hotel_database as get_runtime_motor_database

SECTIONS = {
    'guests': ('hotel_guests', 'hotel.reservations.read', [('First name','firstName'),('Last name','lastName'),('Email','email'),('Demo guest ID','demoGuestId')]),
    'availability': ('availability', 'hotel.rooms.read', [('Date','date'),('Room type','roomTypeName'),('Total demo rooms','totalRooms'),('Reserved demo rooms','reservedRooms'),('Available demo rooms','availableRooms')]),
    'rooms': ('rooms', 'hotel.rooms.read', [('Room','roomNumber','room_number'),('Type','roomTypeName','room_type_name'),('Floor','floor'),('Status','status')]),
    'room-types': ('room_types', 'hotel.properties.read', [('Room type','roomName','room_name','name'),('Category','roomCategory','room_category'),('Occupancy','maxOccupancy','max_occupancy'),('Base rate','basePrice','base_price'),('Currency','currency')]),
    'reservations': ('bookings', 'hotel.reservations.read', [('Reference','bookingRef','booking_ref'),('Room','roomNumber','room_number'),('Arrival','checkIn','check_in'),('Departure','checkOut','check_out'),('Status','status')]),
    'housekeeping': ('housekeeping', 'hotel.operations.read', [('Room','roomNumber','room_number'),('Status','status'),('Priority','priority'),('Assigned to','assignedTo','assigned_to'),('Last cleaned','lastCleaned','last_cleaned')]),
    'maintenance': ('maintenance', 'hotel.operations.read', [('Room','roomNumber','room_number'),('Issue','title','issue','description'),('Priority','priority'),('Status','status')]),
    'staff': ('staff', 'hotel.staff.read', [('Name','name','fullName'),('Role','role','position'),('Department','department'),('Shift','shift'),('Status','status')]),
    'meal-plans': ('meal_plans', 'hotel.properties.read', [('Meal plan','name','planName'),('Code','code'),('Description','description'),('Rate per person/night','pricePerPersonPerNight','price','pricePerPerson')]),
    'rates': ('pricing_rules', 'hotel.finance.read', [('Rule','label','name','ruleName','seasonName'),('Type','type','ruleType'),('Threshold','threshold','startDate'),('Adjustment','discount','value','price','adjustment'),('Unit','unit','endDate')]),
    'amenities': ('amenities', 'hotel.properties.read', [('Amenity','name'),('Facilities','facilities'),('Description','description')]),
    'nearby': ('nearby', 'hotel.properties.read', [('Place','name','title'),('Distance','distance'),('Description','description')]),
    'content': ('pages', 'hotel.properties.read', [('Page','title','name'),('Slug','slug'),('Published','isPublished'),('Summary','description'),('Updated','updatedAt')]),
}

def display_value(value):
    if value is None: return ''
    if isinstance(value, datetime): return value.isoformat()
    if isinstance(value, bool): return 'Yes' if value else 'No'
    if isinstance(value,list): return ', '.join(display_value(v.get('name')) if isinstance(v,dict) else display_value(v) for v in value)[:500]
    if isinstance(value, (str, int, float)): return str(value)[:500]
    return ''

def project_record(doc, columns):
    values = []
    for label, *keys in columns:
        value = next((doc[k] for k in keys if doc.get(k) is not None), None)
        if label == 'Name' and not value:
            value = ' '.join(str(doc.get(k) or '') for k in ('first_name','last_name')).strip() or ' '.join(str(doc.get(k) or '') for k in ('firstName','lastName')).strip()
        values.append(display_value(value))
    return {'id': str(doc.get('id') or doc.get('_id')), 'values': values,
            'sample': bool(doc.get('sampleData') or doc.get('isTest'))}

async def read_section(database_name: str, section: str, *, include_samples: bool, page: int, page_size: int, dataset_version: str | None = None):
    collection, _, columns = SECTIONS[section]
    db = get_runtime_motor_database(get_settings(), database_name=database_name)
    query = {'sampleData': {'$ne': True}, 'isTest': {'$ne': True}}
    projection = {'_id':1,'id':1,'sampleData':1,'isTest':1}
    for _, *keys in columns:
        projection.update({key:1 for key in keys})
    if section == 'staff': projection.update({k:1 for k in ['first_name','last_name','firstName','lastName']})
    if section == 'guests':
        from app.repositories.kalp_hotel.customers import list_documents
        guests = [row for row in await list_documents(db) if not row.get('sampleData') and not row.get('isTest')]
        guests.sort(key=lambda row: str(row['_id']))
        total = len(guests)
        docs = guests[(page-1)*page_size:page*page_size]
    else:
        total = await db[collection].count_documents(query)
        docs = await db[collection].find(query, projection).sort('_id',1).skip((page-1)*page_size).limit(page_size).to_list(length=page_size)
    samples=[]
    if include_samples:
        sample_query={'section':section,'sampleData':True}
        if dataset_version: sample_query['datasetVersion']=dataset_version
        sample_docs=await db['hotel_workspace_samples'].find(sample_query).sort('sampleKey',1).limit(50).to_list(length=50)
        samples=[project_record(d.get('record',{}) | {'id':d['sampleKey'],'sampleData':True},columns) for d in sample_docs]
    return {'section':section,'columns':[c[0] for c in columns], 'items':[project_record(d,columns) for d in docs],
            'total':total,'page':page,'pageSize':page_size,'samples':samples,'observedAt':datetime.now(UTC).isoformat(),
            'source':'registered-business-database','sampleNotice':'Examples are stored separately and do not affect hotel inventory, bookings or revenue.'}
