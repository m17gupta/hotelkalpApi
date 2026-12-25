"""Fresh booking liability over canonical advances and immutable invoice ledgers."""
from fastapi import HTTPException
from app.services.kalp_hotel import booking_advances, source_advances
from app.services.kalp_hotel.mobile_operations import database, booking


async def read(name, identity, *, prefetched_orders: list[dict] | None = None):
    stay=await booking(name,identity)
    if stay.group_id:
        principal=await source_advances.read(name,'group',stay.group_id)
        principal={**principal,'label':'Group room and meal charges','kind':'group','sourceId':stay.group_id}
    else:
        principal=await booking_advances.read(name,identity,check_transaction_support=False)
        principal={**principal,'label':'Room and meal charges','kind':'booking','sourceId':identity}
    if principal.get('sharedInvoice'):principal['label']='Shared invoice charges'
    charges=[principal]
    if prefetched_orders is not None:
        orders=prefetched_orders
    else:
        orders=await database(name)['hotel_service_orders'].find({'bookingId':identity,'status':{'$ne':'cancelled'}}).limit(201).to_list(length=201)
    if len(orders)>200:raise HTTPException(409,'Order billing needs paginated reconciliation before checkout.')
    for order in orders:
        for kind in ('kitchen','service'):
            if any(line['kind']==kind for line in order.get('lines',[])):
                charge=await source_advances.read(name,kind,str(order['_id']))
                charges.append({**charge,'label':order.get('reference',kind.title())+' · '+kind,'kind':kind,'sourceId':str(order['_id'])})
    if any(c['currency']!=principal['currency'] for c in charges):raise HTTPException(409,'Checkout charges use different currencies. Reconcile them separately.')
    due=sum(c['balanceMinor'] for c in charges)
    paid=sum(c['receivedMinor'] for c in charges)
    total=sum(c['chargeMinor'] for c in charges)
    ready=all(c['invoiceReady'] and c.get('mode')!='simulation' and not c.get('overpaidMinor',0) for c in charges)
    return {'bookingId':identity,'currency':principal['currency'],'chargeMinor':total,'receivedMinor':paid,'balanceMinor':due,
            'status':'unrecorded' if any(c['status']=='unrecorded' for c in charges) else 'refund_due' if any(c.get('overpaidMinor',0) for c in charges) else 'paid' if ready and not due else 'partially_paid' if paid else 'unpaid',
            'canCheckout':ready and due==0,'charges':charges,
            'notice':next((c.get('notice') for c in charges if c.get('notice')),''),
            'basis':'Combined invoice balance shared by its linked bookings; do not add it once per booking.' if principal.get('sharedInvoice') else 'Current room, meal and separate service-order liabilities; group charges are shared where applicable.',
            'policy':'Full payment is required before final bill issuance and checkout.'}


async def require_paid(name,identity):
    state=await read(name,identity)
    if not state['canCheckout']:
        raise HTTPException(409, f"Checkout requires full payment. Remaining due: {state['currency']} {state['balanceMinor']/100:.2f}. Record payment and refresh. " + (state['notice'] or ('' if state['balanceMinor'] else 'Review the billing quote or reconciliation first.')))
    return state
