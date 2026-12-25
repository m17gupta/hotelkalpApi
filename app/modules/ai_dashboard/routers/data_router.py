from fastapi import APIRouter, Depends, Query, HTTPException, Body
from app.modules.ai_dashboard.services.data_service import DataService
from app.modules.ai_dashboard.services.auth_service import ensure_db_access, get_current_auth_context, get_current_mongo_uri_for_explorer

router = APIRouter(prefix="/api/data", tags=["Data Explorer"])

def get_data_service(mongo_uri: str = Depends(get_current_mongo_uri_for_explorer)) -> DataService:
    """Inversion of Control: Creates specific Service instance via decoded state URI"""
    return DataService(mongo_uri)

@router.get("/databases")
async def list_databases(
    data: DataService = Depends(get_data_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    try:
        databases = await data.get_databases()
        if auth_context.get("role") == "business_admin":
            tenant_db = auth_context.get("tenant_id")
            return [tenant_db] if tenant_db in databases else []
        return databases
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/{db_name}/collections")
async def list_collections(
    db_name: str,
    data: DataService = Depends(get_data_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    ensure_db_access(db_name, auth_context)
    return await data.get_collections(db_name)

@router.get("/{db_name}/stats")
async def get_db_stats(
    db_name: str,
    data: DataService = Depends(get_data_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    ensure_db_access(db_name, auth_context)
    return await data.get_db_and_collection_stats(db_name)

@router.get("/{db_name}/{collection_name}/documents")
async def list_documents(
    db_name: str,
    collection_name: str,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=500),
    data: DataService = Depends(get_data_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    ensure_db_access(db_name, auth_context)
    return await data.get_documents(db_name, collection_name, skip, limit)

@router.delete("/{db_name}/{collection_name}")
async def flush_collection(
    db_name: str,
    collection_name: str,
    data: DataService = Depends(get_data_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    ensure_db_access(db_name, auth_context)
    count = await data.purge_collection(db_name, collection_name)
    return {"success": True, "message": f"Purged collection {collection_name}", "deletedCount": count}

@router.get("/{db_name}/{collection_name}/schema")
async def get_collection_schema(
    db_name: str,
    collection_name: str,
    data: DataService = Depends(get_data_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    ensure_db_access(db_name, auth_context)
    return await data.extract_collection_schema(db_name, collection_name)

@router.get("/{db_name}/{collection_name}/indexes")
async def get_collection_indexes(
    db_name: str,
    collection_name: str,
    data: DataService = Depends(get_data_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    ensure_db_access(db_name, auth_context)
    return await data.get_indexes(db_name, collection_name)

@router.post("/{db_name}/{collection_name}/query")
async def query_collection(
    db_name: str, 
    collection_name: str, 
    filter_query: dict = Body(..., embed=False),
    limit: int = Query(10, ge=1, le=100),
    data: DataService = Depends(get_data_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    ensure_db_access(db_name, auth_context)
    # Extracts the "query" JSON field sent by the frontend's nested JSON POST
    query_obj = filter_query.get("query", "{}")
    import json
    try:
        # DB-Visualizer sends it as a stringified json payload inside a "query" key
        parsed = json.loads(query_obj)
    except:
        parsed = {}
        
    return await data.execute_query(db_name, collection_name, parsed, limit)

@router.get("/{db_name}/find_by_id/{doc_id}")
async def find_document_by_id(
    db_name: str,
    doc_id: str,
    data: DataService = Depends(get_data_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    ensure_db_access(db_name, auth_context)
    result = await data.find_by_id(db_name, doc_id)
    if not result:
        raise HTTPException(status_code=404, detail="Document not found in any collection")
    return result
