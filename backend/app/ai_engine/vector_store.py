from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_qdrant import QdrantVectorStore
from app.core.config import require_gemini_api_key, settings

COLLECTION_NAME = "knowledge_base"
VECTOR_SIZE = 768  # Gemini text-embedding-004 output size


def get_embeddings():
    return GoogleGenerativeAIEmbeddings(
        model="models/text-embedding-004",
        google_api_key=require_gemini_api_key(),
    )


def get_qdrant_client():
    qdrant_url = getattr(settings, "QDRANT_URL", None)
    qdrant_api_key = getattr(settings, "QDRANT_API_KEY", None)
    env = getattr(settings, "ENVIRONMENT", "development").lower()

    if qdrant_url:
        return QdrantClient(url=qdrant_url, api_key=qdrant_api_key or None)
    if env == "production":
        raise RuntimeError("QDRANT_URL must be configured in production environments")
    return QdrantClient(path=getattr(settings, "QDRANT_PATH", ".qdrant"))


def get_vector_store():
    client = get_qdrant_client()
    # Create collection if it doesn't exist
    existing = [c.name for c in client.get_collections().collections]
    if COLLECTION_NAME not in existing:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
        )
    return QdrantVectorStore(
        client=client,
        collection_name=COLLECTION_NAME,
        embedding=get_embeddings(),
    )
