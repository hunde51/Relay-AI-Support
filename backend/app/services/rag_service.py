"""Extraction, chunking, vector indexing and search for the knowledge base.

Workflow and state changes (jobs, versions, deletion) live in
``knowledge_service``; this module holds the steps that touch file contents,
the embedding provider and Qdrant. Every failure is raised as a classified
``KnowledgeProcessingError`` so no raw provider text reaches customers.
"""
from __future__ import annotations

import asyncio
import hashlib
import threading
from collections import OrderedDict
import html
import io
import logging
import math
import re
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path

from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_engine.vector_store import (
    collection_name,
    embedding_signature,
    ensure_collection,
    get_embeddings,
    get_qdrant_client,
    knowledge_collections,
)
from app.core import knowledge_policy as kp
from app.core.knowledge_policy import KnowledgeProcessingError

logger = logging.getLogger(__name__)

DOCS_DIR = Path(__file__).parents[1] / "ai_engine" / "sample_docs"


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
    """(client, collection) used for writes: the current embedding signature's collection
    (doc 21, D3). Patched in tests."""
    return get_qdrant_client(), collection_name()


# ── Extraction ───────────────────────────────────────────────────────────────

_CID = re.compile(r"\(cid:\d+\)")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES = re.compile(r"[ \t ]+")
_BLANK_LINES = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class Segment:
    """A run of extracted text and the page it came from (``None`` when the format has no
    reliable pages: TXT, MD, DOCX)."""

    text: str
    page: int | None = None


_PDF_ENCRYPTION_ERRORS = ("PDFPasswordIncorrect", "PDFEncryptionError")


def _is_pdf_encryption_error(exc: BaseException) -> bool:
    """Walk the cause/context chain (and wrapped arguments: pdfplumber wraps pdfminer errors in
    ``PdfminerException(original)``) looking for pdfminer's encryption errors."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        e = stack.pop()
        if id(e) in seen:
            continue
        seen.add(id(e))
        if type(e).__name__ in _PDF_ENCRYPTION_ERRORS:
            return True
        stack.extend(x for x in (e.__cause__, e.__context__) if x is not None)
        stack.extend(a for a in getattr(e, "args", ()) if isinstance(a, BaseException))
    return False


def _pdf_segments(path: Path) -> list[Segment]:
    from app.core.config import settings

    max_pages = int(getattr(settings, "KNOWLEDGE_MAX_PDF_PAGES", 500))
    try:
        import pdfplumber

        with pdfplumber.open(str(path)) as pdf:
            if len(pdf.pages) > max_pages:
                raise KnowledgeProcessingError("document_too_large")
            return [Segment(page.extract_text() or "", number) for number, page in enumerate(pdf.pages, 1)]
    except KnowledgeProcessingError:
        raise
    except Exception as exc:
        if _is_pdf_encryption_error(exc):
            logger.warning("knowledge.extract.pdf_encrypted")
            raise KnowledgeProcessingError("encrypted_document") from None
        logger.exception("knowledge.extract.pdf_failed")
        raise KnowledgeProcessingError("extraction_failed") from None


def _docx_heading_level(paragraph) -> int:
    name = (getattr(paragraph.style, "name", "") or "").strip().lower()
    if name == "title":
        return 1
    if name.startswith("heading"):
        digits = name[len("heading"):].strip()
        return max(1, min(int(digits), 6)) if digits.isdigit() else 1
    return 0


def _docx_segments(path: Path) -> list[Segment]:
    """Paragraphs and table cells in body order; headings get ``#`` by level so the chunker can
    split on them. One segment: DOCX has no reliable page numbers."""
    from app.services.storage_service import docx_archive_problem

    try:
        data = path.read_bytes()
    except OSError:
        logger.exception("knowledge.extract.read_failed")
        raise KnowledgeProcessingError("extraction_failed") from None
    if docx_archive_problem(data):  # defence in depth for files stored before the upload rules
        logger.warning("knowledge.extract.docx_rejected")
        raise KnowledgeProcessingError("unsupported_format")
    try:
        import docx
        from docx.table import Table

        document = docx.Document(io.BytesIO(data))
        blocks: list[str] = []
        for item in document.iter_inner_content():
            if isinstance(item, Table):
                seen_cells: set[int] = set()
                for row in item.rows:
                    for cell in row.cells:
                        if id(cell._tc) in seen_cells:  # merged cells repeat the same element
                            continue
                        seen_cells.add(id(cell._tc))
                        text = cell.text.strip()
                        if text:
                            blocks.append(text)
                continue
            text = item.text.strip()
            if not text:
                continue
            level = _docx_heading_level(item)
            blocks.append(f"{'#' * level} {text}" if level else text)
        return [Segment("\n\n".join(blocks), None)]
    except Exception:
        logger.exception("knowledge.extract.docx_failed")
        raise KnowledgeProcessingError("extraction_failed") from None


def extract_segments(storage_path: str | None, content_type: str | None = None) -> list[Segment]:
    """Read the stored file as page-tagged segments. Raises ``KnowledgeProcessingError``."""
    if not storage_path:
        raise KnowledgeProcessingError("extraction_failed")
    path = Path(storage_path)
    if not path.is_file():
        logger.error("knowledge.extract.file_missing", extra={"storage_key": path.name})
        raise KnowledgeProcessingError("extraction_failed")

    ext = path.suffix.lower()
    if ext == ".pdf" or (content_type or "").startswith("application/pdf"):
        return _pdf_segments(path)
    if ext == ".docx":
        return _docx_segments(path)
    if ext in (".txt", ".md", ""):
        try:
            return [Segment(path.read_bytes().decode("utf-8", errors="replace"), None)]
        except OSError:
            logger.exception("knowledge.extract.read_failed")
            raise KnowledgeProcessingError("extraction_failed") from None
    raise KnowledgeProcessingError("unsupported_format")


def extract_text(storage_path: str | None, content_type: str | None = None) -> str:
    """The stored file's text (segments joined). Raises ``KnowledgeProcessingError``."""
    return "\n".join(seg.text for seg in extract_segments(storage_path, content_type))


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("�", " ")
    text = _CID.sub(" ", text)
    text = _CONTROL.sub(" ", text)
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()


def is_meaningful(text: str) -> bool:
    return sum(1 for ch in text if ch.isalnum()) >= kp.MIN_MEANINGFUL_CHARS


# ── Chunking (doc 21, stage 5) ───────────────────────────────────────────────

@dataclass(frozen=True)
class ChunkDraft:
    """One chunk of a build. ``char_start``/``char_end`` are half-open ``[start, end)`` offsets
    in Unicode code points into the build's canonical text, global to the document, so
    ``canonical[char_start:char_end] == text``. Pages are separate: ``page_start``/``page_end``
    are the first and last page the chunk overlaps (``None`` for formats without pages)."""

    index: int
    text: str
    char_start: int
    char_end: int
    page_start: int | None
    page_end: int | None
    token_estimate: int
    content_hash: str


def canonical_text(segments: list[Segment]) -> tuple[str, list[tuple[int | None, int, int]]]:
    """Normalize each segment, drop empty ones, join with ``"\n\n"``.

    Returns the canonical text and the page map ``[(page, start, end)]`` of each segment's
    range. The joiners belong to no page.
    """
    parts: list[str] = []
    page_map: list[tuple[int | None, int, int]] = []
    cursor = 0
    for segment in segments:
        text = normalize_text(segment.text)
        if not text:
            continue
        if parts:
            cursor += len(kp.SEGMENT_JOINER)
        page_map.append((segment.page, cursor, cursor + len(text)))
        parts.append(text)
        cursor += len(text)
    return kp.SEGMENT_JOINER.join(parts), page_map


def _pages_for(page_map: list[tuple[int | None, int, int]], start: int, end: int) -> tuple[int | None, int | None]:
    pages = [page for page, s, e in page_map if page is not None and s < end and e > start]
    return (min(pages), max(pages)) if pages else (None, None)


def build_chunks(segments: list[Segment], cfg: kp.ChunkingConfig) -> tuple[str, list[ChunkDraft]]:
    """Segments → (sha256 of the canonical text, chunks). Pure and deterministic: no
    randomness, clock or I/O; a new splitter is built from ``cfg`` on every call."""
    text, page_map = canonical_text(segments)
    canonical_sha = hashlib.sha256(text.encode()).hexdigest()
    if not text:
        return canonical_sha, []
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=cfg.size,
        chunk_overlap=cfg.overlap,
        separators=list(cfg.separators),
        keep_separator=True,
        strip_whitespace=True,
    )
    drafts: list[ChunkDraft] = []
    cursor = 0
    for piece in splitter.split_text(text):
        if not piece:
            continue
        # Forward-only search: with overlap a chunk starts before the previous one ends, and a
        # repeated paragraph must map to its next occurrence, not the first one.
        start = text.find(piece, cursor)
        if start < 0:
            raise RuntimeError("chunk not found in canonical text")
        end = start + len(piece)
        cursor = start + 1
        if not is_meaningful(piece):
            continue
        assert text[start:end] == piece
        page_start, page_end = _pages_for(page_map, start, end)
        drafts.append(ChunkDraft(
            index=len(drafts), text=piece, char_start=start, char_end=end,
            page_start=page_start, page_end=page_end,
            token_estimate=kp.token_estimate(piece), content_hash=_content_hash(piece),
        ))
    return canonical_sha, drafts


# ── Vector index ─────────────────────────────────────────────────────────────

def point_id(chunk_id: str) -> str:
    """Deterministic Qdrant point id: re-running the same build overwrites."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"relayai:chunk:{chunk_id}"))


# Status codes of the embedding provider (google-genai ``APIError.code``).
_REJECTED_STATUS = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found"}


def classify_embedding_error(exc: BaseException) -> tuple[str, str]:
    """(error code, operator error class) for an embedding failure (doc 21, stage 6).

    Walks ``__cause__``/``__context__`` (langchain wraps google-genai 4xx errors) to the
    provider's status code. 429, 5xx, timeouts and connection errors are transient
    (``embedding_unavailable``, retried by the existing backoff); 400/401/403/404 are
    ``embedding_rejected`` (not retried automatically). Anything unknown is transient,
    bounded by the existing retry limit.
    """
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        code = getattr(e, "code", None)
        if isinstance(code, int) and type(e).__module__.startswith("google"):
            if code == 429:
                return "embedding_unavailable", "rate_limited"
            if code >= 500:
                return "embedding_unavailable", "server_error"
            if code in _REJECTED_STATUS:
                return "embedding_rejected", _REJECTED_STATUS[code]
        name = type(e).__name__
        if isinstance(e, TimeoutError) or "Timeout" in name:
            return "embedding_unavailable", "timeout"
        if isinstance(e, ConnectionError) or name in ("ConnectError", "NetworkError", "RemoteProtocolError"):
            return "embedding_unavailable", "connection"
        e = e.__cause__ or e.__context__
    return "embedding_unavailable", "unknown"


def validate_vectors(vectors, expected: int, dims: int) -> list[list[float]]:
    """Every response must have one finite, non-zero vector of ``dims`` floats per input.
    Anything else is ``embedding_unavailable``: nothing from the batch is used."""
    def bad(reason: str):
        logger.error("knowledge.embedding.invalid_response", extra={"reason": reason, "expected": expected})
        raise KnowledgeProcessingError("embedding_unavailable", "invalid_response")

    if not isinstance(vectors, (list, tuple)) or len(vectors) != expected:
        bad("count")
    out: list[list[float]] = []
    for vec in vectors:
        try:
            values = [float(x) for x in vec]
        except (TypeError, ValueError):
            bad("type")
        if len(values) != dims:
            bad("dimensions")
        if not all(math.isfinite(x) for x in values):
            bad("non_finite")
        if math.sqrt(sum(x * x for x in values)) <= 0:
            bad("zero_norm")
        out.append(values)
    return out


def expected_dimensions() -> int:
    from app.core.config import settings

    return int(settings.EMBEDDING_DIMENSIONS)


def embed_documents(texts: list[str]) -> list[list[float]]:
    """Embed one batch (document task type) and validate the response."""
    try:
        vectors = get_embeddings().embed_documents(texts)
    except Exception as exc:
        code, error_class = classify_embedding_error(exc)
        log = logger.error if code == "embedding_rejected" else logger.warning
        log("knowledge.embedding.failed", extra={"chunks": len(texts), "error_class": error_class})
        raise KnowledgeProcessingError(code, error_class) from None
    return validate_vectors(vectors, len(texts), expected_dimensions())


def upsert_points(chunks: list[tuple[str, str, dict]], vectors: list[list[float]]) -> None:
    """Upsert one embedded batch into the current collection. Raises ``indexing_unavailable``."""
    from qdrant_client.models import PointStruct

    try:
        client, collection = get_index()
        ensure_collection(client, collection, len(vectors[0]))
        points = [
            PointStruct(id=point_id(cid), vector=list(vec), payload={_CONTENT_KEY: text, _METADATA_KEY: meta})
            for (cid, text, meta), vec in zip(chunks, vectors)
        ]
        for start in range(0, len(points), _UPSERT_BATCH):
            client.upsert(collection_name=collection, points=points[start:start + _UPSERT_BATCH], wait=True)
    except Exception:
        logger.exception("knowledge.index.upsert_failed", extra={"chunks": len(chunks)})
        raise KnowledgeProcessingError("indexing_unavailable") from None


def index_chunks(chunks: list[tuple[str, str, dict]]) -> None:
    """Embed and upsert ``(chunk_id, text, metadata)`` tuples in one call (kept for callers
    outside the ingestion job; the job embeds batch by batch)."""
    if not chunks:
        return
    vectors = embed_documents([text for _, text, _ in chunks])
    upsert_points(chunks, vectors)


def count_build(organization_id: str, document_id: str, index_id: str) -> int:
    """Exact number of points of one build in the current collection (organization-scoped)."""
    from qdrant_client.models import Filter

    client, collection = get_index()
    flt = Filter(must=[
        _meta_condition("organization_id", organization_id),
        _meta_condition("document_id", document_id),
        _meta_condition("index_id", index_id),
    ])
    return client.count(collection_name=collection, count_filter=flt, exact=True).count


def delete_vectors(
    organization_id: str,
    *,
    document_id: str | None = None,
    index_id: str | None = None,
) -> None:
    """Delete one organization's vectors by document and/or index build.

    Strict: Qdrant errors propagate (callers keep state and retry). The
    organization condition is always part of the filter. A legacy index id
    (``legacy:<version>``) selects the document's points written before
    index builds existed (they have no ``index_id`` field).
    """
    from qdrant_client.models import Filter, FilterSelector

    if not organization_id or not (document_id or index_id):
        raise ValueError("organization_id and a document or index id are required")
    must = [_meta_condition("organization_id", organization_id)]
    if document_id:
        must.append(_meta_condition("document_id", document_id))
    if kp.is_legacy_index(index_id):
        if not document_id:
            raise ValueError("legacy index deletes need a document id")
        must.append(_meta_missing("index_id"))
    elif index_id:
        must.append(_meta_condition("index_id", index_id))

    # A build's points may be in any knowledge collection (current or older embedding
    # signature, or the pre-doc-21 ``knowledge_base``), so delete from each one that exists.
    client, collection = get_index()
    names = knowledge_collections(client)
    if collection not in names and client.collection_exists(collection):
        names.append(collection)
    selector = FilterSelector(filter=Filter(must=must))
    for name in names:
        client.delete(collection_name=name, points_selector=selector, wait=True)


async def delete_document_vectors(document_id: str, organization_id: str) -> None:
    """Remove all vectors of one document (every version and build). Strict."""
    delete_vectors(organization_id, document_id=document_id)


# ── Search ───────────────────────────────────────────────────────────────────

async def live_indexes(
    db: AsyncSession,
    organization_id: str,
    environment: str,
    source_id: str | None = None,
    *,
    signature: str | None = None,
) -> dict[str, dict]:
    """Searchable index builds: the live build of each active version.

    Only documents with status ``ingested`` in an active organization count,
    so ``deleting``/``deleted``/``failed``/``empty_content`` documents and
    superseded versions or stale builds are never returned.

    Doc 21: only builds made with the current embedding signature count. Their vectors are the
    only ones comparable with the query embedding; legacy (``legacy:*``), old-signature and
    unsigned builds stay out until ``queue_stale_rebuilds`` replaces them. Keys are index ids.
    """
    from app.models.knowledge import (
        KnowledgeDocumentORM, KnowledgeDocumentVersionORM, KnowledgeIngestionJobORM, KnowledgeSourceORM,
    )
    from app.models.org import OrganizationORM

    D, V, S, O = KnowledgeDocumentORM, KnowledgeDocumentVersionORM, KnowledgeSourceORM, OrganizationORM
    J = KnowledgeIngestionJobORM
    signature = signature or embedding_signature()
    q = (
        select(V.indexed_job_id, V.id, V.version_number, D.id, D.title, D.source_id, S.name)
        .join(V, V.id == D.active_version_id)
        .join(O, O.id == D.organization_id)
        .join(J, J.id == V.indexed_job_id)
        .outerjoin(S, S.id == D.source_id)
        .where(
            D.organization_id == organization_id,
            D.environment == environment,
            D.status == kp.DOC_INGESTED,
            O.status == "active",
            V.organization_id == organization_id,
            V.indexed_job_id.is_not(None),
            J.organization_id == organization_id,
            J.embedding_signature == signature,
        )
    )
    if source_id:
        q = q.where(D.source_id == source_id)
    out: dict[str, dict] = {}
    for index_id, version_id, number, doc_id, title, src_id, src_name in (await db.execute(q)).all():
        out[index_id] = {
            "document_id": doc_id, "version_id": version_id, "version_number": number,
            "title": title, "source_id": src_id, "source_name": src_name,
        }
    return out


def embed_query(query: str) -> list[float]:
    """Query embedding (``RETRIEVAL_QUERY`` task type). Raises like the provider does."""
    return get_embeddings().embed_query(query)


# Search waits at most QUERY_EMBEDDING_TIMEOUT_SECONDS per attempt (the client's own timeout is the
# long one used for document batches), tries QUERY_EMBEDDING_ATTEMPTS times, and keeps the last
# QUERY_EMBEDDING_CACHE_SIZE query vectors: a repeated question needs no provider call. Vectors
# depend only on the text and the embedding signature, so the cache never goes stale.
_query_cache: "OrderedDict[tuple[str, str], list[float]]" = OrderedDict()
_query_cache_lock = threading.Lock()


def clear_query_cache() -> None:
    with _query_cache_lock:
        _query_cache.clear()


async def embed_query_bounded(query: str) -> list[float]:
    from app.core.config import settings

    key = (embedding_signature(), query)
    with _query_cache_lock:
        cached = _query_cache.get(key)
        if cached is not None:
            _query_cache.move_to_end(key)
            return cached
    timeout = float(settings.QUERY_EMBEDDING_TIMEOUT_SECONDS)
    attempts = int(settings.QUERY_EMBEDDING_ATTEMPTS)
    last: BaseException | None = None
    for attempt in range(1, attempts + 1):
        started = asyncio.get_running_loop().time()
        try:
            vector = await asyncio.wait_for(asyncio.to_thread(embed_query, query), timeout)
        except asyncio.TimeoutError as exc:
            last = exc
            logger.warning("knowledge.query_embedding.timeout", extra={"attempt": attempt, "timeout_s": timeout})
            continue
        except Exception as exc:  # provider or network trouble: one more try, then the caller's 503
            last = exc
            logger.warning("knowledge.query_embedding.failed", extra={"attempt": attempt,
                                                                      "error": type(exc).__name__})
            if attempt < attempts:
                await asyncio.sleep(min(0.25 * attempt, 1.0))
            continue
        elapsed = asyncio.get_running_loop().time() - started
        if elapsed > 2:
            logger.info("knowledge.query_embedding.slow", extra={"seconds": round(elapsed, 2), "attempt": attempt})
        size = int(settings.QUERY_EMBEDDING_CACHE_SIZE)
        if size > 0:
            with _query_cache_lock:
                _query_cache[key] = vector
                _query_cache.move_to_end(key)
                while len(_query_cache) > size:
                    _query_cache.popitem(last=False)
        return vector
    assert last is not None
    raise last


def _query_points(client, collection: str, vector: list[float], flt, limit: int, threshold: float):
    """Search the current collection. No existence check on the normal path: when the query
    fails, a missing collection means "nothing indexed yet" (``[]``); anything else re-raises
    (the API turns it into 503 ``search_unavailable``)."""
    try:
        return client.query_points(
            collection_name=collection, query=vector, query_filter=flt, limit=limit,
            score_threshold=threshold, with_payload=True,
        ).points
    except Exception:
        try:
            exists = client.collection_exists(collection)
        except Exception:
            exists = True
        if not exists:
            return []
        raise


@dataclass(frozen=True)
class SearchOutcome:
    """Results plus the number of live index builds searched (doc 26). ``live_indexes == 0``
    means the organization has no searchable knowledge at all (``kb_empty``), as opposed to
    knowledge that did not match (``below_threshold``)."""

    results: list[dict]
    live_indexes: int


async def search_knowledge(
    query: str,
    top_k: int = kp.TOP_K_DEFAULT,
    organization_id: str | None = None,
    source_filter: str | None = None,
    score_threshold: float | None = None,
    environment: str = "production",
    *,
    db: AsyncSession | None = None,
    source_id: str | None = None,
) -> list[dict]:
    """Vector similarity search; see ``search_knowledge_detailed`` (same rules, results only)."""
    outcome = await search_knowledge_detailed(
        query, top_k, organization_id, source_filter, score_threshold, environment, db=db, source_id=source_id)
    return outcome.results


async def search_knowledge_detailed(
    query: str,
    top_k: int = kp.TOP_K_DEFAULT,
    organization_id: str | None = None,
    source_filter: str | None = None,
    score_threshold: float | None = None,
    environment: str = "production",
    *,
    db: AsyncSession | None = None,
    source_id: str | None = None,
) -> SearchOutcome:
    """Vector similarity search — STRICTLY organization- and environment-scoped.

    organization_id is REQUIRED. A missing org_id raises ValueError instead of
    silently searching across all tenants (critical multi-tenancy guard).
    Only the live index of each searchable document's active version, built with the current
    embedding signature, is searched (doc 13, doc 21). Results carry document, version, chunk,
    page and offset ids. ``score_threshold`` defaults to ``KNOWLEDGE_SCORE_THRESHOLD`` and is
    applied inside Qdrant.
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
    if score_threshold is None:
        from app.core.config import settings

        score_threshold = float(settings.KNOWLEDGE_SCORE_THRESHOLD)

    if db is None:
        from app.db.database import SessionLocal

        async with SessionLocal() as own:
            live = await live_indexes(own, organization_id, environment, source_id)
    else:
        live = await live_indexes(db, organization_id, environment, source_id)
    if not live:
        return SearchOutcome([], 0)

    from qdrant_client.models import Filter

    base = environment_filter(organization_id, environment)
    must = list(base.must or []) + [_meta_any("index_id", list(live))]
    if source_filter:
        must.append(_meta_condition("source", source_filter))
    flt = Filter(must=must, must_not=base.must_not)

    vector = await embed_query_bounded(query)
    client, collection = get_index()
    points = await asyncio.to_thread(_query_points, client, collection, vector, flt, top_k, score_threshold)

    results = []
    seen_hashes: set[str] = set()
    for point in points:
        payload = point.payload or {}
        meta = payload.get(_METADATA_KEY) or {}
        content = payload.get(_CONTENT_KEY) or ""
        score = float(point.score)
        if score < score_threshold:
            continue
        # Defence in depth: re-check tenant, environment and liveness.
        if meta.get("organization_id") != organization_id:
            continue
        if (meta.get("environment") or "production") != environment:
            continue
        info = live.get(meta.get("index_id"))
        if not info or info["document_id"] != meta.get("document_id"):
            continue
        # The same text twice (e.g. a repeated paragraph) adds nothing to the context.
        digest = meta.get("content_hash") or _content_hash(content)
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        source = meta.get("source") or info["source_name"] or info["title"]
        position = {k: meta.get(k) for k in ("page_start", "page_end", "char_start", "char_end")}
        results.append({
            "chunk_id": meta.get("chunk_id"),
            "document_id": info["document_id"],
            "version_id": info["version_id"],
            "version_number": info["version_number"],
            "title": info["title"],
            "source": source,
            "source_id": info["source_id"],
            "chunk_index": meta.get("chunk_index"),
            **position,
            "content_hash": digest,
            "content": kp.truncate_result(content),
            "score": round(score, 4),
            "citation": {
                "document_id": info["document_id"],
                "version_id": info["version_id"],
                "chunk_id": meta.get("chunk_id"),
                "source": source,
                **position,
            },
        })
    return SearchOutcome(results, len(live))


# ── Context construction (doc 21, stage 7) ───────────────────────────────────

@dataclass(frozen=True)
class ContextBundle:
    """Escaped ``<document>`` blocks for the prompt and the results they contain, in order:
    ``[N]`` in the text is ``used_results[N-1]``. Only ``used_results`` may be cited."""

    text: str
    used_results: list[dict]


_ELLIPSIS = " […]"
_SENTENCE_END = re.compile(r"[.!?。](?=\s|$)")


def _pages_attr(result: dict) -> str:
    start, end = result.get("page_start"), result.get("page_end")
    if start is None:
        return ""
    return str(start) if end in (None, start) else f"{start}-{end}"


def _render_block(number: int, result: dict, content: str) -> str:
    title = html.escape(str(result.get("title") or result.get("source") or ""), quote=True)
    pages = html.escape(_pages_attr(result), quote=True)
    body = html.escape(content, quote=False)
    return f'<document index="{number}" title="{title}" pages="{pages}">{body}</document>'


def _truncate_to_fit(number: int, result: dict, budget: int) -> str | None:
    """The longest prefix of the content, cut at a sentence end (else whitespace), whose
    rendered block plus `` […]`` fits ``budget``. Cuts happen on raw text, before escaping,
    so an entity is never split."""
    content = result.get("content") or ""
    overhead = len(_render_block(number, result, _ELLIPSIS))
    room = budget - overhead
    if room <= 0:
        return None
    # Escaping only grows text: shrink the raw prefix until its escaped form fits.
    cut = min(len(content), room)
    while cut > 0 and len(html.escape(content[:cut], quote=False)) > room:
        cut -= max(1, (len(html.escape(content[:cut], quote=False)) - room))
    if cut <= 0:
        return None
    prefix = content[:cut]
    ends = [m.end() for m in _SENTENCE_END.finditer(prefix)]
    if ends:
        prefix = prefix[:ends[-1]]
    elif cut < len(content):
        space = prefix.rfind(" ")
        if space > 0:
            prefix = prefix[:space]
    prefix = prefix.rstrip()
    if not prefix:
        return None
    return _render_block(number, result, prefix + _ELLIPSIS)


def build_context(results: list[dict], max_chars: int | None = None) -> ContextBundle:
    """Render retrieved results for the prompt within ``max_chars`` (rendered and escaped
    characters, wrappers included). Results are taken in score order; a block that fits is
    included; an oversized first block is truncated (marked ``truncated``); a later block that
    does not fit is skipped and smaller ones after it are still considered. Numbers are
    assigned in inclusion order from 1, so they never have gaps."""
    if max_chars is None:
        from app.core.config import settings

        max_chars = int(settings.KNOWLEDGE_CONTEXT_MAX_CHARS)
    ordered = sorted(results, key=lambda r: float(r.get("score") or 0.0), reverse=True)
    blocks: list[str] = []
    used: list[dict] = []
    total = 0
    for result in ordered:
        number = len(used) + 1
        sep = 1 if blocks else 0  # "\n" between blocks
        block = _render_block(number, result, result.get("content") or "")
        if total + sep + len(block) <= max_chars:
            blocks.append(block)
            used.append({**result, "context_index": number, "truncated": False})
            total += sep + len(block)
            continue
        if not used:
            truncated = _truncate_to_fit(number, result, max_chars)
            if truncated is not None:
                blocks.append(truncated)
                used.append({**result, "context_index": number, "truncated": True})
                total += len(truncated)
    return ContextBundle("\n".join(blocks), used)
