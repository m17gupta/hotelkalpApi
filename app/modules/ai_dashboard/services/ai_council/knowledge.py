from langchain_chroma import Chroma
from langchain_openai import OpenAIEmbeddings
from langchain_core.documents import Document

PERSIST_DIRECTORY = "./data/team_brain"

class AgencyKnowledge:
    def __init__(self):
        # Lazy: created only when first used, after dotenv has loaded OPENAI_API_KEY
        embedding_fn = OpenAIEmbeddings(model="text-embedding-3-large")
        self.db = Chroma(
            persist_directory=PERSIST_DIRECTORY,
            embedding_function=embedding_fn
        )

    def learn_new_memory(
        self,
        content: str,
        source: str,
        agent_name: str,
        tenant_id: str | None = None,
        source_id: str | None = None,
        document_id: str | None = None,
    ):
        """
        Adds a single new piece of knowledge to an Agent's brain.
        """
        print(f"🧠 {agent_name.upper()} is learning from: {source}")

        metadata = {
            "agent": agent_name,  # CRITICAL: The ID card
            "source": source,
        }
        if tenant_id:
            metadata["tenant_id"] = tenant_id
        if source_id:
            metadata["source_id"] = source_id
        if document_id:
            metadata["document_id"] = document_id

        doc = Document(
            page_content=content,
            metadata=metadata
        )
        # Add to the database
        self.db.add_documents([doc])
        return True
