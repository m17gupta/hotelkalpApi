"""Read-only aggregates over saved orders; never combine amounts across currencies."""
from datetime import UTC, datetime, time, timedelta
from fastapi import HTTPException


async def report(database, start, end, financial):
    if end < start or (end-start).days > 365: raise HTTPException(422,'Choose a date range of up to 366 days.')
    since=datetime.combine(start,time.min,tzinfo=UTC)
    until=datetime.combine(end+timedelta(days=1),time.min,tzinfo=UTC)
    date_expr={'$convert':{'input':{'$ifNull':['$createdAt',{'$ifNull':['$created_at','$placed_at']}]},'to':'date','onError':None,'onNull':None}}
    numeric=lambda value:{'$convert':{'input':value,'to':'double','onError':None,'onNull':None}}
    amount={'$ifNull':[numeric({'$ifNull':['$totalMinor',{'$ifNull':['$total_minor','$pricing.totalMinor']}]}),{'$multiply':[numeric({'$ifNull':['$total',{'$ifNull':['$total_amount','$totalAmount']}]}),100]}]}
    base=[{'$project':{'at':date_expr,'currency':{'$toUpper':{'$ifNull':['$currency','UNKNOWN']}},'amount':amount,'status':{'$ifNull':['$status','unknown']},'payment':{'$ifNull':['$paymentStatus',{'$ifNull':['$payment_status','$payment.paymentStatus']}]}}},
          {'$match':{'at':{'$gte':since,'$lt':until}}}]
    metrics={'orders':{'$sum':1},'cancelled':{'$sum':{'$cond':[{'$eq':['$status','cancelled']},1,0]}},'paidOrders':{'$sum':{'$cond':[{'$eq':['$payment','paid']},1,0]}}}
    if financial:
        metrics.update(orderValueMinor={'$sum':{'$cond':[{'$ne':['$status','cancelled']},{'$ifNull':['$amount',0]},0]}},missingAmounts={'$sum':{'$cond':[{'$eq':['$amount',None]},1,0]}})
    pipeline=[*base,{'$facet':{
        'currencies':[{'$group':{'_id':'$currency',**metrics}},{'$sort':{'_id':1}},{'$limit':100}],
        'daily':[{'$group':{'_id':{'day':{'$dateToString':{'date':'$at','format':'%Y-%m-%d','timezone':'UTC'}},'currency':'$currency'},**metrics}},{'$sort':{'_id.day':1,'_id.currency':1}},{'$limit':10000}],
        'statuses':[{'$group':{'_id':'$status','orders':{'$sum':1}}},{'$sort':{'orders':-1}},{'$limit':30}]
    }}]
    rows=await database['commerce_orders'].aggregate(pipeline,maxTimeMS=10000).to_list(length=1)
    data=rows[0] if rows else {'currencies':[],'daily':[],'statuses':[]}
    return {'start':start.isoformat(),'end':end.isoformat(),'timezone':'UTC','financial':financial,
        'currencies':[{'currency':row['_id'],**{key:value for key,value in row.items() if key!='_id'}} for row in data['currencies']],
        'daily':[{**row['_id'],**{key:value for key,value in row.items() if key!='_id'}} for row in data['daily']],
        'statuses':[{'status':row['_id'],'orders':row['orders']} for row in data['statuses']],
        'basis':'Saved order dates in UTC. Order value excludes cancelled orders. Payment status is the recorded order status, not a bank reconciliation.'}
