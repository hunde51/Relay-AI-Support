"""Extraction, chunking, vector indexing and search for the knowledge base.

Workflow and state changes (jobs, versions, deletion) live in
``knowledge_service``; this module holds the steps that touch file contents,
the embedding provider and Qdrant. Every failure is raised as a classified
``KnowledgeProcessingError`` so no raw provider text reaches customers.
"""
from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
import uuid
from pathlib import Path

from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_engine.vector_store import COLLECTION_NAME, get_embeddings, get_qdrant_client, get_vector_store
from app.core import knowledge_policy as kp
from app.core.knowledge_policy import KnowledgeProcessingError

logger = logging.getLogger(__name__)

DOCS_DIR = Path(__file__).parents[1] / "ai_engine" / "sample_docs"
splitter = RecursiveCharacterTextSplitter(chunk_size=kp.CHUNK_SIZE, chunk_overlap=kp.CHUNK_OVERLAP)


# langchain_qdrant stores Document.metadata under this payload key, so payload
# filters must address ``metadata.<field>`` (a bare ``organization_id`` key
# matches nothing: searches returned no results and deletes removed nothing).
_META = "metadata."
_CONTENT_KEY = "page_content"
_METADATA_KEY = "metadata"
_UPSERT_BATCH = 128


def _meta_condition(field: str, value: str):
    from qdrant_client.models import FieldCondition, MatchValue

    return FieldCondition(key=f"{_META}{field}", match=MatchValue(value=value))


def _meta_any(field: str, values: list[str]):
    from qdrant_client.models import FieldCondition, MatchAny

    return FieldCondition(key=f"{_META}{field}", match=MatchAny(any=values))


def _meta_missing(field: str):
    from qdrant_client.models import IsEmptyCondition, PayloadField

    return IsEmptyCondition(is_empty=PayloadField(key=f"{_META}{field}"))


def environment_filter(organization_id: str, environment: str):
    """Qdrant filter for one organization's data in one environment.

    Vectors written before environments existed carry no ``environment``
    field and are production data, so production is "not test".
    """
    from qdrant_client.models import Filter

    org = _meta_condition("organization_id", organization_id)
    if environment == "test":
        return Filter(must=[org, _meta_condition("environment", "test")])
    return Filter(must=[org], must_not=[_meta_condition("environment", "test")])


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def get_index():
    """(client, collection) used for writes and deletes. Patched in tests."""
    return get_qdrant_client(), COLLECTION_NAME


def _ensure_collection(client, collection: str, size: int) -> None:
    from qdrant_client.models import Distance, PayloadSchemaType, VectorParams

    existing = {c.name for c in client.get_collections().collections}
    if collection in existing:
        return
    client.create_collection(collection_name=collection, vectors_config=VectorParams(size=size, distance=Distance.COSINE))
    for field in ("organization_id", "document_id", "index_id", "environment"):
        try:
            client.create_payload_index(collection, f"{_META}{field}", field_schema=PayloadSchemaType.KEYWORD)
        except Exception:  # local mode has no payload indexes; harmless
            pass


# ── Extraction ───────────────────────────────────────────────────────────────

_CID = re.compile(r"\(cid:\d+\)")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES = re.compile(r"[ \t ]+")
_BLANK_LINES = re.compile(r"\n{3,}")


def extract_text(storage_path: str | None, content_type: str | None = None) -> str:
    """Read the stored file's text. Raises ``KnowledgeProcessingError``."""
    if not storage_path:
        raise KnowledgeProcessingError("extraction_failed")
    path = Path(storage_path)
    if not path.is_file():
        logger.error("knowledge.extract.file_missing", extra={"storage_key": path.name})
        raise KnowledgeProcessingError("extraction_failed")

    ext = path.suffix.lower()
    if ext == ".pdf" or (content_type or "").startswith("application/pdf"):
        try:
            import pdfplumber

            parts = []
            with pdfplumber.open(str(path)) as pdf:
                for page in pdf.pages:
                    parts.append(page.extract_text() or "")
            return "\n".join(parts)
        except Exception:
            logger.exception("knowledge.extract.pdf_failed")
            raise KnowledgeProcessingError("extraction_failed") from None
    if ext in (".txt", ".md", ""):
        try:
            return path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            logger.exception("knowledge.extract.read_failed")
            raise KnowledgeProcessingError("extraction_failed") from None
    raise KnowledgeProcessingError("unsupported_format")


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("�", " ")
    text = _CID.sub(" ", text)
    text = _CONTROL.sub(" ", text)
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()


def is_meaningful(text: str) -> bool:
    return sum(1 for ch in text if ch.isalnum()) >= kp.MIN_MEANINGFUL_CHARS


def split_chunks(text: str) -> list[str]:
    """Normalized text → chunks that each contain meaningful text."""
    return [c.strip() for c in splitter.split_text(text) if c.strip() and is_meaningful(c)]


# ── Vector index ─────────────────────────────────────────────────────────────

def point_id(chunk_id: str) -> str:
    """Deterministic Qdrant point id: re-running the same build overwrites."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"relayai:chunk:{chunk_id}"))


def index_chunks(chunks: list[tuple[str, str, dict]]) -> None:
    """Embed and upsert ``(chunk_id, text, metadata)`` tuples.

    Raises ``embedding_unavailable`` or ``indexing_unavailable``.
    """
    if not chunks:
        return
    texts = [text for _, text, _ in chunks]
    try:
        vectors = get_embeddings().embed_documents(texts)
    except Exception:
        logger.exception("knowledge.embedding.failed", extra={"chunks": len(texts)})
        raise KnowledgeProcessingError("embedding_unavailable") from None
    if len(vectors) != len(texts) or any(not v for v in vectors):
        logger.error("knowledge.embedding.incomplete", extra={"expected": len(texts), "got": len(vectors)})
        raise KnowledgeProcessingError("embedding_unavailable")

    from qdrant_client.models import PointStruct

    try:
        client, collection = get_index()
        _ensure_collection(client, collection, len(vectors[0]))
        points = [
            PointStruct(id=point_id(cid), vector=list(vec), payload={_CONTENT_KEY: text, _METADATA_KEY: meta})
            for (cid, text, meta), vec in zip(chunks, vectors)
        ]
        for start in range(0, len(points), _UPSERT_BATCH):
            client.upsert(collection_name=collection, points=points[start:start + _UPSERT_BATCH], wait=True)
    except Exception:
        logger.exception("knowledge.index.upsert_failed", extra={"chunks": len(chunks)})
        raise KnowledgeProcessingError("indexing_unavailable") from None


def delete_vectors(
    organization_id: str,
    *,
    document_id: str | None = None,
    index_id: str | None = None,
) -> None:
    """Delete one organization's vectors by document and/or index build.

    Strict: Qdrant errors propagate (callers keep state and retry). The
    organization condition is always part of the filter. ``index_id`` equal
    to ``LEGACY_INDEX_ID`` selects the document's points written before index
    builds existed (they have no ``index_id`` field).
    """
    from qdrant_client.models import Filter, FilterSelector

    if not organization_id or not (document_id or index_id):
        raise ValueError("organization_id and a document or index id are required")
    must = [_meta_condition("organization_id", organization_id)]
    if document_id:
        must.append(_meta_condition("document_id", document_id))
    if index_id == kp.LEGACY_INDEX_ID:
        if not document_id:
            raise ValueError("legacy index deletes need a document id")
        must.append(_meta_missing("index_id"))
    elif index_id:
        must.append(_meta_condition("index_id", index_id))

    client, collection = get_index()
    existing = {c.name for c in client.get_collections().collections}
    if collection not in existing:
        return  # nothing was ever indexed
    client.delete(collection_name=collection, points_selector=FilterSelector(filter=Filter(must=must)), wait=True)


async def delete_document_vectors(document_id: str, organization_id: str) -> None:
    """Remove all vectors of one document (every version and build). Strict."""
    delete_vectors(organization_id, document_id=document_id)


# ── Search ───────────────────────────────────────────────────────────────────

async def live_indexes(
    db: AsyncSession,
    organization_id: str,
    environment: str,
    source_id: str | None = None,
) -> dict[str, dict]:
    """Searchable index builds: the live build of each active version.

    Only documents with status ``ingested`` in an active organization count,
    so ``deleting``/``deleted``/``failed``/``empty_content`` documents and
    superseded versions or stale builds are never returned.
    Keys are index ids, except legacy builds keyed ``legacy:<document_id>``.
    """
    from app.models.knowledge import KnowledgeDocumentORM, KnowledgeDocumentVersionORM, KnowledgeSourceORM
    from app.models.org import OrganizationORM

    D, V, S, O = KnowledgeDocumentORM, KnowledgeDocumentVersionORM, KnowledgeSourceORM, OrganizationORM
    q = (
        select(V.indexed_job_id, V.id, V.version_number, D.id, D.title, D.source_id, S.name)
        .join(V, V.id == D.active_version_id)
        .join(O, O.id == D.organization_id)
        .outerjoin(S, S.id == D.source_id)
        .where(
            D.organization_id == organization_id,
            D.environment == environment,
            D.status == kp.DOC_INGESTED,
            O.status == "active",
            V.organization_id == organization_id,
            V.indexed_job_id.is_not(None),
        )
    )
    if source_id:
        q = q.where(D.source_id == source_id)
    out: dict[str, dict] = {}
    for index_id, version_id, number, doc_id, title, src_id, src_name in (await db.execute(q)).all():
        key = f"{kp.LEGACY_INDEX_ID}:{doc_id}" if index_id == kp.LEGACY_INDEX_ID else index_id
        out[key] = {
            "document_id": doc_id, "version_id": version_id, "version_number": number,
            "title": title, "source_id": src_id, "source_name": src_name,
        }
    return out


async def search_knowledge(
    query: str,
    top_k: int = kp.TOP_K_DEFAULT,
    organization_id: str | None = None,
    source_filter: str | None = None,
    score_threshold: float = 0.5,
    environment: str = "production",
    *,
    db: AsyncSession | None = None,
    source_id: str | None = None,
) -> list[dict]:
    """Vector similarity search — STRICTLY organization- and environment-scoped.

    organization_id is REQUIRED. A missing org_id raises ValueError instead of
    silently searching across all tenants (critical multi-tenancy guard).
    Only the live index of each searchable document's active version is
    searched (doc 13). Results carry document, version and chunk ids.
    """
    if not organization_id:
        # Never allow an unscoped search — this would leak every org's knowledge.
        raise ValueError(
            "organization_id is required for knowledge search "
            "(tenant isolation guard)"
        )
    if environment not in ("test", "production"):
        raise ValueError("environment must be 'test' or 'production'")
    query = kp.validate_query(query)
    top_k = kp.validate_top_k(top_k)
    if source_filter is not None:
        source_filter = str(source_filter).strip()[: kp.SOURCE_FILTER_MAX_CHARS] or None

    if db is None:
        from app.db.database import SessionLocal

        async with SessionLocal() as own:
            live = await live_indexes(own, organization_id, environment, source_id)
    else:
        live = await live_indexes(db, organization_id, environment, source_id)
    if not live:
        return []

    from qdrant_client.models import Filter

    base = environment_filter(organization_id, environment)
    builds = [k for k in live if not k.startswith(f"{kp.LEGACY_INDEX_ID}:")]
    legacy_docs = [v["document_id"] for k, v in live.items() if k.startswith(f"{kp.LEGACY_INDEX_ID}:")]
    should = []
    if builds:
        should.append(_meta_any("index_id", builds))
    if legacy_docs:
        should.append(Filter(must=[_meta_any("document_id", legacy_docs), _meta_missing("index_id")]))
    must = list(base.must or [])
    if source_filter:
        must.append(_meta_condition("source", source_filter))
    flt = Filter(must=must, must_not=base.must_not, should=should)

    store = get_vector_store()
    raw = store.similarity_search_with_score(query, k=top_k, filter=flt)

    results = []
    for doc, score in raw:
        meta = doc.metadata or {}
        if score < score_threshold:
            continue
        # Defence in depth: re-check tenant, environment and liveness.
        if meta.get("organization_id") != organization_id:
            continue
        if (meta.get("environment") or "production") != environment:
            continue
        idx = meta.get("index_id")
        info = live.get(idx) if idx else live.get(f"{kp.LEGACY_INDEX_ID}:{meta.get('document_id')}")
        if not info or info["document_id"] != meta.get("document_id"):
            continue
        source = meta.get("source") or info["source_name"] or info["title"]
        results.append({
            "chunk_id": meta.get("chunk_id"),
            "document_id": info["document_id"],
            "version_id": info["version_id"],
            "version_number": info["version_number"],
            "title": info["title"],
            "source": source,
            "source_id": info["source_id"],
            "chunk_index": meta.get("chunk_index"),
            "content": kp.truncate_result(doc.page_content),
            "score": round(float(score), 4),
            "citation": {
                "document_id": info["document_id"],
                "version_id": info["version_id"],
                "chunk_id": meta.get("chunk_id"),
                "source": source,
            },
        })
    return results
