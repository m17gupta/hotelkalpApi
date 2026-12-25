import os
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langchain_chroma import Chroma
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser
from app.schemas.website_structure import WebsiteConfig

class KalpaArchitect:
    def __init__(self):
        # 1. Connect to the "Brain" we just created
        # We point it to the same folder where seed.py stored the data
        self.vector_db = Chroma(
            persist_directory="./data/kalpa_knowledge",
            embedding_function=OpenAIEmbeddings(model="text-embedding-3-small")
        )
        
        # 2. Set up the LLM (The reasoning engine)
        # Temperature=0.3 keeps it creative but focused on your rules
        self.llm = ChatOpenAI(model="gpt-4o", temperature=0.3)
        
        # 3. Define the Persona
        self.prompt = ChatPromptTemplate.from_template("""
        You are Kalpa, the expert AI Architect for KalpTree.
        
        CONTEXT FROM PLATFORM MANUAL:
        {context}
        
        USER REQUEST:
        {question}
        
        YOUR GOAL:
        Act as a helpful consultant. Use the CONTEXT to suggest the best modules 
        and structure for the user's business. 
        
        GUIDELINES:
        - If the user's business type matches a specific module (e.g., Hotel -> Booking), explicitly recommend it.
        - Be professional, enthusiastic, and clear.
        - Keep answers concise (under 4 sentences if possible).
        """)

    def consult(self, user_query: str):
        # A. Retrieve relevant knowledge (RAG)
        # We look for the 3 most relevant rules in the database
        results = self.vector_db.similarity_search(user_query, k=3)
        
        # Combine the content of the found documents
        context_text = "\n\n".join([doc.page_content for doc in results])
        
        # B. Generate the response
        chain = self.prompt | self.llm | StrOutputParser()
        response = chain.invoke({"context": context_text, "question": user_query})
        
        return response
    
    def generate_blueprint(self, business_summary: str):
        """
        Creates the JSON structure for the website.
        """
        # 1. Retrieve technical rules on how to build
        # We specifically search for "output_format" rules
        results = self.vector_db.similarity_search("JSON configuration output format", k=2)
        rules = "\n".join([doc.page_content for doc in results])

        # 2. The Structured Prompt
        # We tell the LLM to strictly follow the 'WebsiteConfig' Pydantic model
        structured_llm = self.llm.with_structured_output(WebsiteConfig)

        prompt = ChatPromptTemplate.from_template("""
        You are the Lead Architect. Generate a full Website Configuration.
        
        PLATFORM RULES:
        {rules}
        
        BUSINESS DETAILS:
        {summary}
        
        INSTRUCTIONS:
        - Create a multi-page site structure.
        - Choose a theme color that fits the business vibe.
        - enable relevant modules (e.g., 'booking' for hotels).
        - Generate realistic text for the hero and about sections.
        """)
        
        # 3. Generate
        chain = prompt | structured_llm
        website_json = chain.invoke({"rules": rules, "summary": business_summary})
        
        return website_json