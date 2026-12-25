from datetime import date, datetime
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from app.core.authz import require_permission
from app.services import travel_lifecycle

router=APIRouter(prefix='/analytics',tags=['Travel analytics'])

@router.get('/overview')
async def overview(response:Response,start:date,end:date,session=Depends(require_permission('travel.bookings.read'))):
 if end<start or (end-start).days>366:raise HTTPException(422,'Choose a date range up to 366 days.')
 db=travel_lifecycle.database(session.tenant_db_name)
 rows=await db['travel_bookings'].find({}).limit(10001).to_list(length=10001)
 if len(rows)>10000:raise HTTPException(409,'Narrow the Travel analytics range.')
 def day(value):
  try:return date.fromisoformat(str(value)[:10])
  except (ValueError,TypeError):return None
 created=[row for row in rows if (value:=day(row.get('createdAt'))) and start<=value<=end]
 departing=[row for row in rows if (value:=day(row.get('departure_date'))) and start<=value<=end]
 response.headers['Cache-Control']='private, no-store'
 return {'range':{'start':start.isoformat(),'end':end.isoformat()},'createdBookings':len(created),'departingBookings':len(departing),
         'invoiceRevenue':None,'payments':None,'notice':'Created bookings and departures use different date axes. Revenue and payments are unavailable unless their authoritative finance sources are joined.'}
