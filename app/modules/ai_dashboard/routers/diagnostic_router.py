from fastapi import APIRouter, Depends
from app.modules.ai_dashboard.services.diagnostic_service import SchemaAnalysisService
from app.modules.ai_dashboard.services.auth_service import ensure_db_access, get_current_auth_context, get_current_mongo_uri_for_explorer
from app.modules.ai_dashboard.services.semantic_search import perform_semantic_search
from app.modules.ai_dashboard.schemas.diagnostic import SemanticQueryRequest, SemanticQueryResponse

router = APIRouter(prefix="/api/diagnostic", tags=["Diagnostic Introspection"])

def get_diagnostic_service(mongo_uri: str = Depends(get_current_mongo_uri_for_explorer)) -> SchemaAnalysisService:
    return SchemaAnalysisService(mongo_uri)

@router.get("/{db_name}/analyze-schema")
async def analyze_db_schema(
    db_name: str,
    diagnostic: SchemaAnalysisService = Depends(get_diagnostic_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    """
    Returns a Node-Edge mapped graph analyzing implicitly related
    ObjectIds. It actively queries relationships to flag broken links
    and checks usage maps to identify mathematically orphaned collections.
    """
    ensure_db_access(db_name, auth_context)
    return await diagnostic.analyze_schema(db_name)

@router.post("/{db_name}/semantic-search", response_model=SemanticQueryResponse)
async def semantic_search(
    db_name: str,
    request: SemanticQueryRequest,
    diagnostic: SchemaAnalysisService = Depends(get_diagnostic_service),
    auth_context: dict = Depends(get_current_auth_context),
):
    """
    Takes a natural language query and uses an LLM to map the query intent
    against the actual schema of the requested database.
    """
    ensure_db_access(db_name, auth_context)
    # 1. First, fetch the current schema layout so the LLM knows what exists
    graph_data = await diagnostic.analyze_schema(db_name)
    nodes = graph_data.get("nodes", [])
    
    # 2. Pass the question, history, and the available schema nodes to our custom AI router
    return perform_semantic_search(query=request.query, chat_history=request.chat_history, schema=nodes)
