"""Hotel is the authenticated business; historical property wrappers are inert adapters."""
from contextvars import ContextVar
from copy import deepcopy
from fastapi import HTTPException
from app.db.mongo import get_runtime_motor_database as raw_database

property_scope = ContextVar('hotel_property_scope', default=None)

# Billing identity/templates and number allocation are business-wide. Keeping
# the existing sequence authority prevents duplicate numbers across properties.
SHARED_COLLECTIONS = frozenset({'document_settings', 'document_templates', 'hotel_invoice_counters', 'hotel_invoice_numbers','hotel_order_counters','hotel_order_numbers','hotel_booking_sources'})

def property_identity(database_name):
    return database_name

class PropertyCollection:
    def __init__(self, collection, scope, name):
        self.collection, self.scope, self.name = collection, scope, name

    def query(self, query=None):
        query=deepcopy(query or {})
        if self.name == 'hotel_inventory_locks' and not self.scope.get('legacy') and '_id' in query:
            if not isinstance(query['_id'],str): raise HTTPException(422,'A lock identity is required.')
            query['_id'] = query['_id']+':'+self.scope['id']
        own = {'_property_id':self.scope['id']}
        if self.scope.get('legacy'):
            own = {'$or':[own, {'_property_id':'legacy'}, {'_property_id':{'$exists':False}}]}
        return {'$and':[query,own]}

    def document(self, document):
        document=deepcopy(document)
        if '_property_id' in document and document['_property_id'] != self.scope['id']:
            raise HTTPException(422,'Moving operational records between properties is not supported.')
        document['_property_id']=self.scope['id']
        if self.name == 'hotel_inventory_locks' and not self.scope.get('legacy'): document['_id']=str(document['_id'])+':'+self.scope['id']
        return document

    def update(self, update, upsert=False):
        if not isinstance(update,dict) or not update or any(not key.startswith('$') for key in update):
            raise HTTPException(422,'Scoped updates require update operators.')
        update=deepcopy(update)
        for operator,fields in update.items():
            if not isinstance(fields,dict): raise HTTPException(422,'Invalid scoped update.')
            paths=list(fields)
            if operator == '$rename': paths += list(fields.values())
            if any(str(path).split('.')[0] in {'_property_id','_id'} for path in paths):
                raise HTTPException(422,'Moving operational records between properties is not supported.')
        if upsert: update.setdefault('$setOnInsert',{})['_property_id']=self.scope['id']
        return update

    def find(self, query=None, *args, **kwargs): return self.collection.find(self.query(query),*args,**kwargs)
    async def find_one(self, query=None, *args, **kwargs): return await self.collection.find_one(self.query(query),*args,**kwargs)
    async def count_documents(self, query=None, **kwargs): return await self.collection.count_documents(self.query(query),**kwargs)
    async def insert_one(self, document, **kwargs):
        return await self.collection.insert_one(self.document(document),**kwargs)
    async def insert_many(self, documents, **kwargs):
        return await self.collection.insert_many([self.document(doc) for doc in documents],**kwargs)
    async def update_one(self, query, update, **kwargs):
        scoped=self.query(query)
        values=self.update(update,kwargs.get('upsert',False))
        if kwargs.get('upsert') and '_id' in query and not isinstance(query['_id'],dict):
            values['$setOnInsert']['_id']=scoped['$and'][0]['_id']
        return await self.collection.update_one(scoped,values,**kwargs)
    async def update_many(self, query, update, **kwargs):
        return await self.collection.update_many(self.query(query),self.update(update,kwargs.get('upsert',False)),**kwargs)
    async def find_one_and_update(self, query, update, **kwargs):
        return await self.collection.find_one_and_update(self.query(query),self.update(update,kwargs.get('upsert',False)),**kwargs)
    async def replace_one(self, query, replacement, **kwargs):
        return await self.collection.replace_one(self.query(query),self.document(replacement),**kwargs)
    async def delete_one(self, query, **kwargs): return await self.collection.delete_one(self.query(query),**kwargs)
    async def delete_many(self, query, **kwargs): return await self.collection.delete_many(self.query(query),**kwargs)

class PropertyDatabase:
    def __init__(self, database, scope): self.database,self.scope=database,scope
    def __getitem__(self, name):
        if name in SHARED_COLLECTIONS: return self.database[name]
        return PropertyCollection(self.database[name],self.scope,name)
    @property
    def name(self): return self.database.name
    @property
    def client(self): return self.database.client

def get_hotel_database(settings, *, database_name):
    # Routes validate this database against the authenticated SQL business.
    # Old headers/context and _property_id no longer partition its Hotel data.
    return raw_database(settings,database_name=database_name)
