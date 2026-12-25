import json
import asyncio
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
# Import agents
from .agents import kalpa_brain, chitra_brain, veda_brain, drishti_brain, maya_brain, WebsiteSchema

router = APIRouter()

class ProjectRequest(BaseModel):
    user_message: str

class RefineRequest(BaseModel):
    user_change_request: str
    current_website_code: dict

def sse_event(event: str, data: dict) -> str:
    """Format a Server-Sent Event"""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"

@router.post("/start_project")
async def start_team_project(request: ProjectRequest):
    print(f"🚀 Project started: {request.user_message}")

    # 1. Kalpa (Returns a Dictionary now, NOT an object)
    kalpa_plan_dict = await kalpa_brain(request.user_message)
    
    # CRITICAL FIX: Convert Dict to String so Chitra can read it
    kalpa_plan_str = json.dumps(kalpa_plan_dict, indent=2)
    print(f"📋 Kalpa's Plan:\n{kalpa_plan_str}")

    # 2. Chitra (Takes the String version)
    # Chitra returns an AIMessage object, so we USE .content here
    chitra_design_msg = await chitra_brain(kalpa_plan_str)
    chitra_design_content = chitra_design_msg.content
    print(f"🎨 Chitra's Design: {chitra_design_content}")

    # 3. Veda (Takes Chitra's text)
    veda_code = await veda_brain(chitra_design_content)
    print(f"💻 Veda's Draft: Generated {len(veda_code.get('pages', []))} pages.")

    # 4. MAYA (The Visual Engine)
    print("🎨 Maya is generating AI assets...")
    visual_code = await maya_brain(veda_code)

    # 5. Drishti (QA)
    print("🕵️‍♀️ Drishti is reviewing...")
    final_build = await drishti_brain(visual_code)
    
    final_json_str = json.dumps(final_build, indent=2)

    return {
        "plan": kalpa_plan_str,          # Return the string version
        "design": chitra_design_content, # Return Chitra's text
        "code_structure": final_json_str 
    }

# ============================================================
# SSE STREAMING ENDPOINT — Real-time agent output
# ============================================================
@router.post("/start_project_stream")
async def start_team_project_stream(request: ProjectRequest):
    """Stream each agent's output via Server-Sent Events as they complete."""
    
    async def event_generator():
        try:
            # --- KALPA ---
            yield sse_event("agent_start", {"agent": "kalpa", "status": "working", "message": "Kalpa is analyzing your business..."})
            await asyncio.sleep(0.1)
            
            kalpa_plan_dict = await kalpa_brain(request.user_message)
            kalpa_plan_str = json.dumps(kalpa_plan_dict, indent=2)
            
            yield sse_event("agent_done", {"agent": "kalpa", "data": kalpa_plan_dict, "raw": kalpa_plan_str})
            await asyncio.sleep(0.1)
            
            # --- CHITRA ---
            yield sse_event("agent_start", {"agent": "chitra", "status": "working", "message": "Chitra is designing the style guide..."})
            await asyncio.sleep(0.1)
            
            chitra_design_msg = await chitra_brain(kalpa_plan_str)
            chitra_design_content = chitra_design_msg.content
            
            yield sse_event("agent_done", {"agent": "chitra", "data": chitra_design_content})
            await asyncio.sleep(0.1)
            
            # --- VEDA ---
            yield sse_event("agent_start", {"agent": "veda", "status": "working", "message": "Veda is writing the code..."})
            await asyncio.sleep(0.1)
            
            veda_code = await veda_brain(chitra_design_content)
            
            # Stream the code line-by-line for real-time viewing
            yield sse_event("code_stream_start", {"agent": "veda", "business_name": veda_code.get("business_name", ""), "theme_color": veda_code.get("theme_color", "")})
            await asyncio.sleep(0.05)
            
            for page in veda_code.get("pages", []):
                yield sse_event("code_page_start", {"slug": page.get("slug", ""), "title": page.get("title", "")})
                await asyncio.sleep(0.05)
                
                for block in page.get("blocks", []):
                    yield sse_event("code_block_start", {"id": block.get("id", ""), "label": block.get("label", ""), "category": block.get("category", "")})
                    await asyncio.sleep(0.05)
                    
                    # Stream content line by line
                    lines = (block.get("content", "") or "").split("\n")
                    for line in lines:
                        yield sse_event("code_line", {"line": line})
                        await asyncio.sleep(0.02)  # 20ms per line for typewriter effect
                    
                    yield sse_event("code_block_end", {"id": block.get("id", "")})
                    await asyncio.sleep(0.05)
            
            yield sse_event("code_stream_end", {})
            yield sse_event("agent_done", {"agent": "veda", "data": veda_code})
            await asyncio.sleep(0.1)
            
            # --- MAYA ---
            yield sse_event("agent_start", {"agent": "maya", "status": "working", "message": "Maya is generating AI images..."})
            await asyncio.sleep(0.1)
            
            visual_code = await maya_brain(veda_code)
            
            yield sse_event("agent_done", {"agent": "maya", "data": visual_code})
            await asyncio.sleep(0.1)
            
            # --- DRISHTI ---
            yield sse_event("agent_start", {"agent": "drishti", "status": "working", "message": "Drishti is running QA checks..."})
            await asyncio.sleep(0.1)
            
            final_build = await drishti_brain(visual_code)
            
            yield sse_event("agent_done", {"agent": "drishti", "data": final_build})
            await asyncio.sleep(0.1)
            
            # --- COMPLETE ---
            yield sse_event("pipeline_complete", {
                "plan": kalpa_plan_str,
                "design": chitra_design_content,
                "code_structure": json.dumps(final_build, indent=2)
            })
            
        except Exception as e:
            yield sse_event("error", {"message": str(e)})
    
    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Access-Control-Allow-Origin": "*"
        }
    )

@router.post("/refine_project")
async def refine_team_project(request: RefineRequest):
    print(f"🔄 Refinement requested: {request.user_change_request}")

    # 1. Direct Veda to Edit
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_core.output_parsers import JsonOutputParser
    from .agents import get_llm
    
    prompt = ChatPromptTemplate.from_template("""
    You are Veda, the Lead Coder.
    TASK: Update this specific website JSON based on the user's request.
    
    USER REQUEST: {request}
    CURRENT JSON: {current_code}
    
    IMPORTANT: 
    - The website uses a **BLOCK-BASED ARCHITECTURE**.
    - If adding sections, add new BLOCKS to the 'blocks' list.
    - Keep the 'MAYA: ...' format for images.
    - Return the FULL updated JSON matching the schema.
    
    {format_instructions}
    """)
    
    parser = JsonOutputParser(pydantic_object=WebsiteSchema)
    chain = prompt | get_llm() | parser
    
    updated_code = await chain.ainvoke({
        "request": request.user_change_request,
        "current_code": request.current_website_code,
        "format_instructions": parser.get_format_instructions()
    })

    print("✅ Veda applied the changes.")

    # 2. MAYA MUST RUN HERE TOO!
    print("🎨 Maya is updating the visuals...")
    visual_updated_code = await maya_brain(updated_code)
    
    return {
        "status": "updated",
        "code_structure": json.dumps(visual_updated_code, indent=2)
    }

# ============================================================
# NEW: CHAT STREAMING ENDPOINT — Router + Conversation
# ============================================================
@router.post("/chat_stream")
async def chat_with_team_stream(request: ProjectRequest):
    """
    Intelligent Router:
    1. DECIDES if User wants to CHAT or BUILD.
    2. If CHAT -> Streams text response from Kalpa (LLM).
    3. If BUILD -> Streams confirmation -> Triggers the Agent Pipeline.
    """
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_core.output_parsers import StrOutputParser
    from .agents import get_llm

    async def event_generator():
        try:
            # --- 1. ROUTER STEP ---
            # Classify intent
            router_prompt = ChatPromptTemplate.from_template("""
            You are the Gatekeeper for the Kalpa AI Council.
            
            USER INPUT: {input}
            
            YOUR TASK: Classify the user's intent into exactly one of these two categories:
            
            1. **CHAT** - The user is greeting, asking general questions, looking for advice, or just talking. 
               Examples: "Hi", "What can you do?", "I need advice on a restaurant name", "Tell me about yourself".
               
            2. **BUILD** - The user explicitly wants to generate, build, create, or design a website or project.
               Examples: "Build a website for my cafe", "I need a landing page for a gym", "Create a portfolio site".
            
            OUTPUT ONLY THE WORD "CHAT" OR "BUILD".
            """)
            
            router_chain = router_prompt | get_llm() | StrOutputParser()
            intent = await router_chain.ainvoke({"input": request.user_message})
            intent = intent.strip().upper()
            
            print(f"🚦 Router Decision: {intent}")

            if intent == "CHAT":
                yield sse_event("agent_start", {"agent": "kalpa", "status": "active", "message": "Kalpa is typing..."})
                
                # --- CHAT MODE ---
                # Validates that we are just talking. Stream the LLM response.
                
                chat_prompt = ChatPromptTemplate.from_template("""
                You are **Kalpa**, the leader of the AI Council. 
                You are professional, concise, and helpful.
                
                The user is chatting with you. Answer their question or engage in conversation.
                If they ask about building websites, explain that you have a team of agents (Chitra, Veda, Maya, Drishti) ready to help, and ask them to describe their dream website to start.
                
                USER: {input}
                
                KALPA:
                """)
                
                chat_chain = chat_prompt | get_llm() | StrOutputParser()
                
                # Stream the response chunks
                async for chunk in chat_chain.astream({"input": request.user_message}):
                    yield sse_event("chat_message", {"sender": "Kalpa", "message": chunk})
                    await asyncio.sleep(0.01)
                
                yield sse_event("chat_done", {})

            else:
                # --- BUILD MODE ---
                # User wants to build. Trigger the pipeline.
                
                # 1. Acknowledge command in chat
                yield sse_event("chat_message", {"sender": "Kalpa", "message": "Understood. I'll assemble the team to build this for you right now."})
                yield sse_event("chat_done", {})
                await asyncio.sleep(0.5)
                
                # 2. Trigger the existing pipeline logic (inline here for streaming)
                
                # --- KALPA (Analysis) ---
                yield sse_event("agent_start", {"agent": "kalpa", "status": "working", "message": "Kalpa is analyzing your business requirements..."})
                
                kalpa_plan_dict = await kalpa_brain(request.user_message)
                kalpa_plan_str = json.dumps(kalpa_plan_dict, indent=2)
                
                yield sse_event("agent_done", {"agent": "kalpa", "data": kalpa_plan_dict, "raw": kalpa_plan_str})
                
                # --- CHITRA (Design) ---
                yield sse_event("agent_start", {"agent": "chitra", "status": "working", "message": "Chitra is crafting the visual style guide..."})
                
                chitra_design_msg = await chitra_brain(kalpa_plan_str)
                chitra_design_content = chitra_design_msg.content
                
                yield sse_event("agent_done", {"agent": "chitra", "data": chitra_design_content})
                
                # --- VEDA (Code) ---
                yield sse_event("agent_start", {"agent": "veda", "status": "working", "message": "Veda is engineering the frontend code..."})
                
                veda_code = await veda_brain(chitra_design_content)
                
                # Stream code meta-data for UI setup
                yield sse_event("code_stream_start", {
                    "agent": "veda", 
                    "business_name": veda_code.get("business_name", ""), 
                    "theme_color": veda_code.get("theme_color", "")
                })
                
                # Mock streaming of blocks since we have the full object
                for page in veda_code.get("pages", []):
                    yield sse_event("code_page_start", {"slug": page.get("slug", ""), "title": page.get("title", "")})
                    await asyncio.sleep(0.05)
                    
                    for block in page.get("blocks", []):
                        # Just send the block for the UI to render
                        yield sse_event("code_block_start", {"id": block.get("id", "")})
                        await asyncio.sleep(0.05)
                
                yield sse_event("agent_done", {"agent": "veda", "data": veda_code})
                
                # --- MAYA (Visuals) ---
                yield sse_event("agent_start", {"agent": "maya", "status": "working", "message": "Maya is generating custom AI imagery..."})
                
                visual_code = await maya_brain(veda_code)
                
                yield sse_event("agent_done", {"agent": "maya", "data": visual_code})
                
                # --- DRISHTI (QA) ---
                yield sse_event("agent_start", {"agent": "drishti", "status": "working", "message": "Drishti is performing quality assurance..."})
                
                final_build = await drishti_brain(visual_code)
                
                yield sse_event("agent_done", {"agent": "drishti", "data": final_build})
                
                # --- COMPLETE ---
                yield sse_event("pipeline_complete", {
                    "plan": kalpa_plan_str,
                    "design": chitra_design_content,
                    "code_structure": json.dumps(final_build, indent=2)
                })

        except Exception as e:
            print(f"Error in chat stream: {e}")
            yield sse_event("error", {"message": str(e)})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Access-Control-Allow-Origin": "*"
        }
    )