"""Business-wide command retries preserve historical IDs without selecting a property."""
from fastapi import HTTPException


async def command_identity(database, collection, build):
    current = build(database.name)
    table = database[collection]
    scopes = await table.aggregate([
        {'$match':{'_property_id':{'$exists':True}}},
        {'$group':{'_id':'$_property_id'}},{'$limit':1001},
    ]).to_list(length=1001)
    if len(scopes)>1000:
        raise HTTPException(409,'Historical command provenance exceeds the supported reconciliation limit.')
    identities = [current]+[build(database.name+':property:'+str(row['_id'])) for row in scopes if row['_id']]
    matches = await table.find({'_id':{'$in':identities}},{'_id':1}).limit(2).to_list(length=2)
    if len(matches)>1:
        raise HTTPException(409,'This request key identifies multiple historical business records. Review the saved records before continuing.')
    return matches[0]['_id'] if matches else current


async def singleton_record(table, identity):
    """Read one business configuration, preserving a sole historical record's ID.

    Ambiguous configurations require reconciliation, never selection of a property.
    """
    current = await table.find_one({'_id': identity})
    if current is not None:
        return current
    rows = await table.find({}).limit(2).to_list(length=2)
    if len(rows) > 1:
        raise HTTPException(409, 'Multiple historical business configurations require reconciliation before editing this setting.')
    return rows[0] if rows else None
