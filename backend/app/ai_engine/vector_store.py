"""Embedding model, embedding signature and Qdrant collections (doc 21, D1–D3).

A vector can only be compared with a query embedded the same way. Everything that shapes the
vector space is captured in one canonical descriptor (``embedding_descriptor``); its hash is
the ``embedding_signature`` stored on each index build and in each Qdrant payload, and each
signature gets its own collection (``collection_name``), so vectors from different models,
dimensions or input formats never share a collection.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import weakref

from qdrant_client import QdrantClient

from app.core import knowledge_policy as kp
from app.core.config import require_gemini_api_key, settings

logger = logging.getLogger(__name__)

DESCRIPTOR_VERSION = 1
DISTANCE = "cosine"
DOCUMENT_TASK_TYPE = "RETRIEVAL_DOCUMENT"
QUERY_TASK_TYPE = "RETRIEVAL_QUERY"
NORMALIZATION = "none-cosine-distance"

# The collection used before doc 21 (text-embedding-004). Not queried any more; its points are
# still deleted with their documents, and the rollout procedure (stage 8) drops it.
LEGACY_COLLECTION = "knowledge_base"
COLLECTION_PREFIX = "kb_"


# ── Signature ────────────────────────────────────────────────────────────────

def embedding_descriptor() -> dict:
    """Everything that shapes the vector space (D2). Keys are sorted when serialised."""
    return {
        "descriptor_version": DESCRIPTOR_VERSION,
        "provider": settings.EMBEDDING_PROVIDER,
        "model": settings.EMBEDDING_MODEL,
        "dimensions": int(settings.EMBEDDING_DIMENSIONS),
        "distance": DISTANCE,
        "document_task_type": DOCUMENT_TASK_TYPE,
        "query_task_type": QUERY_TASK_TYPE,
        "normalization": NORMALIZATION,
        "input_format": kp.EMBEDDING_INPUT_FORMAT,
        "text_normalization": kp.TEXT_NORMALIZATION_VERSION,
    }


def canonical_json(value: dict) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def descriptor_hash(descriptor: dict | None = None) -> str:
    return hashlib.sha256(canonical_json(descriptor or embedding_descriptor()).encode()).hexdigest()[:12]


def embedding_signature(descriptor: dict | None = None) -> str:
    """``<model>@<dims>#<hash12>``, e.g. ``gemini-embedding-001@768#3f2a…``."""
    d = descriptor or embedding_descriptor()
    return f"{d['model']}@{d['dimensions']}#{descriptor_hash(d)}"


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:40] or "model"


def collection_name(descriptor: dict | None = None) -> str:
    """``kb_<model-slug>_<dims>_<hash12>`` (D3)."""
    d = descriptor or embedding_descriptor()
    return f"{COLLECTION_PREFIX}{_slug(d['model'])}_{d['dimensions']}_{descriptor_hash(d)}"


def is_knowledge_collection(name: str) -> bool:
    return name == LEGACY_COLLECTION or name.startswith(COLLECTION_PREFIX)


# ── Embeddings client ────────────────────────────────────────────────────────

_embeddings: dict[str, object] = {}
_embeddings_lock = threading.Lock()


def _apply_timeout(embeddings, seconds: float) -> None:
    """Set the request timeout on the underlying google-genai client.

    ``GoogleGenerativeAIEmbeddings.request_options`` is declared but unused in
    langchain-google-genai 4.2.x, and google-genai sends ``timeout=None`` (no timeout) unless
    ``HttpOptions.timeout`` (milliseconds) is set, so it is set there.
    """
    try:
        embeddings.client._api_client._http_options.timeout = int(seconds * 1000)
    except AttributeError:
        logger.warning("knowledge.embedding.timeout_not_applied")


def get_embeddings():
    """One embeddings client per signature (documents → RETRIEVAL_DOCUMENT, queries →
    RETRIEVAL_QUERY: the library's defaults, matching the descriptor)."""
    signature = embedding_signature()
    client = _embeddings.get(signature)
    if client is not None:
        return client
    with _embeddings_lock:
        client = _embeddings.get(signature)
        if client is None:
            from langchain_google_genai import GoogleGenerativeAIEmbeddings

            client = GoogleGenerativeAIEmbeddings(
                model=settings.EMBEDDING_MODEL,
                google_api_key=require_gemini_api_key(),
                output_dimensionality=int(settings.EMBEDDING_DIMENSIONS),
            )
            _apply_timeout(client, float(settings.EMBEDDING_REQUEST_TIMEOUT_SECONDS))
            _embeddings[signature] = client
    return client


# ── Qdrant ───────────────────────────────────────────────────────────────────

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
            _clients[key] = QdrantClient(url=qdrant_url, api_key=qdrant_api_key or None,
                                         timeout=int(getattr(settings, "QDRANT_TIMEOUT_SECONDS", 10)))
        return _clients[key]
    if env == "production":
        raise RuntimeError("QDRANT_URL must be configured in production environments")
    key = ("path", getattr(settings, "QDRANT_PATH", ".qdrant"))
    if key not in _clients:
        _clients[key] = QdrantClient(path=key[1])
    return _clients[key]


PAYLOAD_INDEX_FIELDS = ("organization_id", "document_id", "index_id", "environment")

# (id(client), collection) → weak reference to the client the collection was checked on.
_ensured: dict[tuple[int, str], weakref.ref] = {}
_ensured_lock = threading.Lock()


def _vector_size(info) -> int | None:
    vectors = info.config.params.vectors
    size = getattr(vectors, "size", None)
    if size is None and isinstance(vectors, dict) and vectors:
        size = getattr(next(iter(vectors.values())), "size", None)
    return size


def _is_local(client) -> bool:
    """Local (path or :memory:) mode: payload indexes are not supported there."""
    return type(getattr(client, "_client", None)).__name__ == "QdrantLocal"


_local_index_notice = False


def ensure_payload_indexes(client, name: str) -> list[str]:
    """Create any missing tenant/keyword payload index (also on collections that already
    exist). ``metadata.organization_id`` is a tenant index (Qdrant >= 1.11). Returns the fields
    that are still missing (always all of them in local mode, which has no payload indexes)."""
    global _local_index_notice
    from qdrant_client.models import KeywordIndexParams, PayloadSchemaType

    schema = client.get_collection(name).payload_schema or {}
    missing = [f for f in PAYLOAD_INDEX_FIELDS if f"metadata.{f}" not in schema]
    if not missing:
        return []
    if _is_local(client):
        if not _local_index_notice:
            logger.info("knowledge.qdrant.local_mode_no_payload_indexes")
            _local_index_notice = True
        return missing
    for field in missing:
        params = (KeywordIndexParams(type="keyword", is_tenant=True) if field == "organization_id"
                  else PayloadSchemaType.KEYWORD)
        try:
            client.create_payload_index(name, f"metadata.{field}", field_schema=params, wait=True)
        except Exception:
            logger.exception("knowledge.qdrant.payload_index_failed", extra={"field": field})
    schema = client.get_collection(name).payload_schema or {}
    return [f for f in PAYLOAD_INDEX_FIELDS if f"metadata.{f}" not in schema]


def ensure_collection(client, name: str, dims: int) -> None:
    """Create the collection when missing; refuse a collection of another dimension; make sure
    the payload indexes exist (existing collections included).

    Checked once per process for each (client, collection).
    """
    key = (id(client), name)
    ref = _ensured.get(key)
    if ref is not None and ref() is client:
        return
    with _ensured_lock:
        ref = _ensured.get(key)
        if ref is not None and ref() is client:
            return
        from qdrant_client.models import Distance, VectorParams

        if client.collection_exists(name):
            size = _vector_size(client.get_collection(name))
            if size is not None and size != dims:
                raise RuntimeError(
                    f"Qdrant collection {name!r} has vector size {size}, expected {dims}"
                )
        else:
            client.create_collection(
                collection_name=name, vectors_config=VectorParams(size=dims, distance=Distance.COSINE)
            )
        ensure_payload_indexes(client, name)
        _ensured[key] = weakref.ref(client)


def knowledge_collections(client) -> list[str]:
    """Every knowledge collection that exists (current, older signatures, legacy)."""
    return [c.name for c in client.get_collections().collections if is_knowledge_collection(c.name)]
