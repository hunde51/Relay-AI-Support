import hashlib
from datetime import UTC, datetime
from pathlib import Path

from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_engine.vector_store import COLLECTION_NAME, get_qdrant_client, get_vector_store
from app.db.models import KnowledgeChunkORM

DOCS_DIR = Path(__file__).parents[1] / "ai_engine" / "sample_docs"
splitter = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=50)


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def ingest_documents(organization_id: str = "__seed__") -> dict:
    """Ingest built-in sample docs (no DB chunk tracking — seed only)."""
    docs = []
    for file in DOCS_DIR.glob("*.txt"):
        text = file.read_text()
        chunks = splitter.create_documents([text], metadatas=[{"source": file.name, "organization_id": organization_id}])
        docs.extend(chunks)

    store = get_vector_store()
    store.add_documents(docs)
    return {"ingested": len(docs), "sources": [f.name for f in DOCS_DIR.glob("*.txt")]}


async def delete_document_vectors(document_id: str, organization_id: str) -> None:
    """Remove all vectors belonging to (organization_id, document_id) from Qdrant."""
    try:
        from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

        client = get_qdrant_client()
        existing = [c.name for c in client.get_collections().collections]
        if COLLECTION_NAME not in existing:
            return
        client.delete(
            collection_name=COLLECTION_NAME,
            points_selector=FilterSelector(
                filter=Filter(
                    must=[
                        FieldCondition(key="organization_id", match=MatchValue(value=organization_id)),
                        FieldCondition(key="document_id", match=MatchValue(value=document_id)),
                    ]
                )
            ),
        )
    except Exception:
        # Best effort in test environments where Qdrant is mocked or uninitialized
        return


async def ingest_document_file(
    db: AsyncSession,
    storage_path: str | None,
    title: str,
    document_id: str,
    organization_id: str,
    source_name: str = "",
    *,
    force: bool = False,
) -> dict:
    """
    Ingest a single uploaded document file.
    - Chunks the text
    - When force=True, clears existing chunks and vectors first for idempotent re-index
    - Skips chunks whose content_hash already exists in knowledge_chunks (dedup)
    - Stores each new chunk in Qdrant with chunk_id as point payload
    - Stores each new chunk in knowledge_chunks table
    """
    if not storage_path or not Path(storage_path).exists():
        raise FileNotFoundError(f"File not found: {storage_path}")

    if force:
        await db.execute(
            delete(KnowledgeChunkORM).where(
                KnowledgeChunkORM.document_id == document_id,
                KnowledgeChunkORM.organization_id == organization_id,
            )
        )
        await delete_document_vectors(document_id, organization_id)

    # Extract text — PDF or plain text
    if storage_path.endswith(".pdf"):
        import pdfplumber
        text_parts = []
        with pdfplumber.open(storage_path) as pdf:
            for page in pdf.pages:
                page_text = page.extract_text()
                if page_text:
                    text_parts.append(page_text)
        text = "\n".join(text_parts)
    else:
        text = Path(storage_path).read_text(errors="replace")
    raw_chunks = splitter.split_text(text)

    # Load existing hashes for this document to avoid re-ingesting unchanged chunks
    existing_hashes_result = await db.execute(
        select(KnowledgeChunkORM.content_hash).where(
            KnowledgeChunkORM.document_id == document_id
        )
    )
    existing_hashes = {row[0] for row in existing_hashes_result.all()}

    store = get_vector_store()
    new_chunks = []
    orm_chunks = []

    for idx, chunk_text in enumerate(raw_chunks):
        content_hash = _content_hash(chunk_text)
        if content_hash in existing_hashes:
            continue  # skip unchanged chunk

        chunk_id = f"{document_id}-{idx}"
        new_chunks.append(
            (
                chunk_id,
                chunk_text,
                {
                    "chunk_id": chunk_id,
                    "document_id": document_id,
                    "organization_id": organization_id,
                    "source": source_name or title,
                    "chunk_index": idx,
                },
            )
        )
        orm_chunks.append(
            KnowledgeChunkORM(
                id=chunk_id,
                organization_id=organization_id,
                document_id=document_id,
                chunk_index=str(idx),
                content=chunk_text,
                content_hash=content_hash,
                token_count=str(len(chunk_text.split())),
                embedding_id=chunk_id,
                metadata_json={"source": source_name or title},
                created_at=datetime.now(UTC).replace(tzinfo=None).isoformat(),
            )
        )

    if new_chunks:
        from langchain_core.documents import Document

        lc_docs = [
            Document(page_content=text, metadata=meta)
            for _, text, meta in new_chunks
        ]
        store.add_documents(lc_docs)

        for orm in orm_chunks:
            db.add(orm)
        # caller commits

    return {
        "ingested": len(new_chunks),
        "skipped": len(raw_chunks) - len(new_chunks),
        "document_id": document_id,
    }


async def search_knowledge(
    query: str,
    top_k: int = 4,
    organization_id: str | None = None,
    source_filter: str | None = None,
    score_threshold: float = 0.5,
) -> list[dict]:
    """
    Vector similarity search — STRICTLY organization-scoped.

    organization_id is REQUIRED. A missing org_id raises ValueError instead of
    silently searching across all tenants (critical multi-tenancy guard).
    Returns results with chunk_id, document_id, source, content, score.
    Results below score_threshold are excluded.
    """
    if not organization_id:
        # Never allow an unscoped search — this would leak every org's knowledge.
        raise ValueError(
            "organization_id is required for knowledge search "
            "(tenant isolation guard)"
        )

    store = get_vector_store()

    # Build Qdrant filter — organization filter is always applied
    from qdrant_client.models import Filter, FieldCondition, MatchValue

    conditions: list = [
        FieldCondition(key="organization_id", match=MatchValue(value=organization_id))
    ]
    if source_filter:
        conditions.append(
            FieldCondition(key="source", match=MatchValue(value=source_filter))
        )
    filter_obj = Filter(must=conditions)

    results = store.similarity_search_with_score(query, k=top_k, filter=filter_obj)

    return [
        {
            "chunk_id": doc.metadata.get("chunk_id"),
            "document_id": doc.metadata.get("document_id"),
            "source": doc.metadata.get("source"),
            "content": doc.page_content,
            "score": round(float(score), 4),
        }
        for doc, score in results
        if score >= score_threshold
    ]
