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


_clients: dict[tuple, QdrantClient] = {}


def get_qdrant_client():
    """One shared client per target.

    Local (path) mode locks its folder, so a second client in the same
    process fails; reusing one client also avoids a connection per request.
    """
    qdrant_url = getattr(settings, "QDRANT_URL", None)
    qdrant_api_key = getattr(settings, "QDRANT_API_KEY", None)
    env = getattr(settings, "ENVIRONMENT", "development").lower()

    if qdrant_url:
        key = ("url", qdrant_url)
        if key not in _clients:
            _clients[key] = QdrantClient(url=qdrant_url, api_key=qdrant_api_key or None)
        return _clients[key]
    if env == "production":
        raise RuntimeError("QDRANT_URL must be configured in production environments")
    key = ("path", getattr(settings, "QDRANT_PATH", ".qdrant"))
    if key not in _clients:
        _clients[key] = QdrantClient(path=key[1])
    return _clients[key]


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
