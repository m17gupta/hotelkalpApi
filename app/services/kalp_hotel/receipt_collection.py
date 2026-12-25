"""Confirmed guest collections stay separate from hotel cash and agent settlement."""
from fastapi import HTTPException
from bson import ObjectId
from app.db.hotel_scope import PropertyDatabase


def split(events):
    hotel=agent=0
    for row in events:
        if row.get('kind','receipt')!='receipt':continue
        if row.get('collector','hotel')=='agent':agent+=row['amountMinor']
        else:hotel+=row['amountMinor']
    return {'hotelReceivedMinor':hotel,'agentCollectedMinor':agent,
            'agentSettlementStatus':'not_recorded' if agent else 'not_applicable'}


async def validate(database,payload,booking_ids):
    if payload.get('collector')=='agent' and len(payload.get('collectorName','').strip())<2:
        raise HTTPException(422,'Name the OTA or agent that confirmed collection from the guest.')
    proof=payload.get('proofId')
    if proof:
        # Media is business-scoped; the caller already resolved these bookings
        # through the active property before invoking this validator.
        media_database = database.database if isinstance(database, PropertyDatabase) else database
        if not ObjectId.is_valid(proof) or not await media_database['media'].find_one({'_id':ObjectId(proof),'category':'payment','visibility':'private','relatedId':{'$in':booking_ids}}):
            raise HTTPException(422,'Choose private payment evidence for this booking.')


def metadata(payload):
    return {'collector':payload.get('collector','hotel'),'collectorName':payload.get('collectorName','').strip(),
            'proofId':payload.get('proofId'),'paymentMethod':payload.get('paymentMethod') or payload.get('method'),
            'confirmation':'operator_confirmed'}
