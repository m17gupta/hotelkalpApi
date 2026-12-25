# app/kalpa/brain.py
from langchain_openai import OpenAIEmbeddings
from langchain_community.vectorstores import Chroma
from langchain_core.documents import Document

class KalpaBrain:
    def __init__(self, persist_dir="./data/kalpa_knowledge"):
        self.embeddings = OpenAIEmbeddings(model="text-embedding-3-small")
        self.persist_dir = persist_dir
        self.vector_db = Chroma(
            persist_directory=self.persist_dir, 
            embedding_function=self.embeddings
        )

    def seed_platform_knowledge(self, docs_list: list[dict]):
        """
        Seeds KalpTree's platform rules into Kalpa.
        Each doc should have 'content' and 'metadata'.
        """
        documents = [
            Document(page_content=d['content'], metadata=d['metadata']) 
            for d in docs_list
        ]
        self.vector_db.add_documents(documents)
        return "Seeding complete!"

    def search_knowledge(self, query: str):
        return self.vector_db.similarity_search(query, k=3)