import os
import json
from typing import List, Dict, Any
from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage
from app.modules.ai_dashboard.schemas.diagnostic import SemanticQueryResponse
from app.modules.ai_dashboard.core.config import settings

# Pull the API key from our Pydantic Settings class which automatically reads the .env file
api_key = settings.OPENAI_API_KEY or "placeholder_key_please_update_env"

llm = ChatOpenAI(
    model="gpt-4o", 
    temperature=0,
    api_key=api_key
)

def perform_semantic_search(query: str, chat_history: List[Dict[str, str]], schema: List[Dict[str, Any]]) -> SemanticQueryResponse:
    """
    Takes a natural language query and the current database schema.
    Uses an LLM to determine which collections match the user's intent.
    """
    
    # Extract just the collection names to save context window and focus the LLM
    collection_names = [node["data"]["label"] for node in schema if "data" in node and "label" in node["data"]]
    collections_str = ", ".join(collection_names)
    
    system_prompt = f"""
    You are KalpTree AI, a highly intelligent and conversational Database Architecture Assistant.
    Your job is to assist the user by answering questions about their currently active MongoDB architecture.
    
    The currently available collections in their database are: {collections_str}
    
    When responding, you must ALWAYS output a valid JSON object matching this exact schema:
    {{
      "message": "Your conversational, friendly, and expert response in Markdown formatting.",
      "collections": ["exact_name_1", "exact_name_2"]
    }}
    
    IMPORTANT RULES:
    1. The "message" field should contain your chat reply. Keep it concise, helpful, and friendly. 
    2. The "collections" field must be an array of strings representing the exact collection names you are discussing or highlighting. If you are not discussing any specific collections (e.g. general greeting), return an empty array [].
    3. Do NOT include markdown code block syntax (like ```json) in your final output, just raw JSON.
    """
    
    messages = [SystemMessage(content=system_prompt)]
    
    # Pack up the chat history context
    for msg in chat_history:
        if msg.get("role") == "user":
            messages.append(HumanMessage(content=msg.get("content", "")))
        else:
            messages.append(AIMessage(content=msg.get("content", "")))
    
    # Add the newest query
    messages.append(HumanMessage(content=query))
    
    try:
        response_msg = llm.invoke(messages)
        response_text = response_msg.content.strip()
        
        # Clean up potential markdown formatting if the model disobeys instructions
        if response_text.startswith("```json"):
            response_text = response_text[7:]
        if response_text.startswith("```"):
            response_text = response_text[3:]
        if response_text.endswith("```"):
            response_text = response_text[:-3]
            
        parsed_json = json.loads(response_text)
        
        chat_message = parsed_json.get("message", "I mapped those collections for you.")
        matched_collections = parsed_json.get("collections", [])
        
        if not isinstance(matched_collections, list):
            matched_collections = []
            
        return SemanticQueryResponse(message=chat_message, matched_collections=matched_collections)
    except Exception as e:
        print(f"Error during AI Chat Assistant processing: {e}")
        # Fail gracefully
        return SemanticQueryResponse(
            message="Sorry, I ran into an error trying to process your request. Check the server logs.", 
            matched_collections=[]
        )
