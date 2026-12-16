"""Knowledge-base business rules in one place (doc 13).

Statuses, customer-safe error codes, source types and search limits. API
routes, the ingestion worker and the RAG service all read from here so the
rules cannot drift apart.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# ── Document statuses ────────────────────────────────────────────────────────
DOC_PENDING = "pending"
DOC_PROCESSING = "processing"
DOC_INGESTED = "ingested"
DOC_EMPTY_CONTENT = "empty_content"
DOC_FAILED = "failed"
DOC_DELETING = "deleting"
DOC_DELETED = "deleted"
DOCUMENT_STATUSES = (
    DOC_PENDING, DOC_PROCESSING, DOC_INGESTED, DOC_EMPTY_CONTENT, DOC_FAILED, DOC_DELETING, DOC_DELETED,
)
# Documents in these states are hidden from every list (deleted) or search.
DOC_GONE = (DOC_DELETING, DOC_DELETED)

# ── Version statuses ─────────────────────────────────────────────────────────
VER_PENDING = "pending"
VER_PROCESSING = "processing"
VER_INGESTED = "ingested"
VER_EMPTY_CONTENT = "empty_content"
VER_FAILED = "failed"
VER_CANCELED = "canceled"
VER_SUPERSEDED = "superseded"
VER_DELETED = "deleted"
VERSION_STATUSES = (
    VER_PENDING, VER_PROCESSING, VER_INGESTED, VER_EMPTY_CONTENT, VER_FAILED,
    VER_CANCELED, VER_SUPERSEDED, VER_DELETED,
)

# ── Ingestion job statuses ───────────────────────────────────────────────────
JOB_QUEUED = "queued"
JOB_PROCESSING = "processing"
JOB_COMPLETED = "completed"
JOB_FAILED = "failed"
JOB_CANCELED = "canceled"
JOB_STATUSES = (JOB_QUEUED, JOB_PROCESSING, JOB_COMPLETED, JOB_FAILED, JOB_CANCELED)
JOB_ACTIVE = (JOB_QUEUED, JOB_PROCESSING)
JOB_FINISHED = (JOB_COMPLETED, JOB_FAILED, JOB_CANCELED)

JOB_KIND_INGEST = "ingest"    # first publication of a version
JOB_KIND_REINDEX = "reindex"  # rebuild the index of the already-active version
JOB_KINDS = (JOB_KIND_INGEST, JOB_KIND_REINDEX)

# Index ids of chunks/vectors written before index builds existed are
# ``legacy:<version_id>`` (set by the doc-13 migration). Their Qdrant points
# carry no ``index_id`` payload field and are selected by document id.
LEGACY_INDEX_PREFIX = "legacy:"

# Embedding input (doc 21, D2). Part of the embedding signature: changing either value (what is
# embedded, or how ``rag_service.normalize_text`` normalizes it) changes the signature.
EMBEDDING_INPUT_FORMAT = "chunk-text-v1"       # the normalized chunk text only, no title prefix
TEXT_NORMALIZATION_VERSION = "nfkc-v1"


def legacy_index_id(version_id: str) -> str:
    return f"{LEGACY_INDEX_PREFIX}{version_id}"


def is_legacy_index(index_id: str | None) -> bool:
    return bool(index_id) and index_id.startswith(LEGACY_INDEX_PREFIX)

# ── Retry, timeout and retention policy ──────────────────────────────────────
MAX_AUTO_RETRIES = 3
RETRY_BASE_SECONDS = 30            # 30 s, 60 s, 120 s
PROCESSING_TIMEOUT_SECONDS = 600   # Celery soft limit; stale jobs reaped after this + grace
STALE_JOB_GRACE_SECONDS = 300
VERSION_RETENTION_DAYS = 30        # superseded original files kept for recovery
CLOSURE_RETENTION_DAYS = 30        # closed organization's knowledge kept for recovery
CLEANUP_BACKOFF_SECONDS = 60       # deletion cleanup retries: 60 s doubling, capped
CLEANUP_BACKOFF_MAX_SECONDS = 3600


def retry_delay_seconds(auto_retry_number: int) -> int:
    """Exponential backoff for the n-th automatic retry (1-based)."""
    return RETRY_BASE_SECONDS * (2 ** max(0, auto_retry_number - 1))


def cleanup_delay_seconds(attempts: int) -> int:
    return min(CLEANUP_BACKOFF_SECONDS * (2 ** max(0, attempts - 1)), CLEANUP_BACKOFF_MAX_SECONDS)


# ── Customer-safe errors ─────────────────────────────────────────────────────
@dataclass(frozen=True)
class KnowledgeErrorSpec:
    message: str
    transient: bool = False       # retried automatically (worker only)
    retryable: bool = True        # may be retried manually


ERRORS: dict[str, KnowledgeErrorSpec] = {
    "unsupported_format": KnowledgeErrorSpec("This file format is not supported.", retryable=False),
    "empty_content": KnowledgeErrorSpec(
        "No searchable text was found in this document. Please upload a text-based document.",
        retryable=False,
    ),
    "extraction_failed": KnowledgeErrorSpec("We couldn't extract content from this document."),
    "embedding_unavailable": KnowledgeErrorSpec(
        "Document processing is temporarily unavailable. Please try again.", transient=True,
    ),
    "indexing_unavailable": KnowledgeErrorSpec("Search indexing is temporarily unavailable.", transient=True),
    "processing_timeout": KnowledgeErrorSpec("Document processing took too long. Please retry.", transient=True),
    # Doc 21: an encrypted or oversized file won't succeed on a retry; a rejected embedding
    # request (bad request, auth, unknown model) needs an operator fix, then a manual retry.
    "encrypted_document": KnowledgeErrorSpec(
        "This document is password-protected or encrypted. Please upload an unprotected copy.",
        retryable=False,
    ),
    "document_too_large": KnowledgeErrorSpec(
        "This document has too many pages to process. Please split it into smaller files.",
        retryable=False,
    ),
    "embedding_rejected": KnowledgeErrorSpec(
        "Document processing failed because of a configuration problem. Please try again later.",
    ),
    "duplicate_document": KnowledgeErrorSpec(
        "A document with identical content already exists in this workspace.", retryable=False,
    ),
    "organization_inactive": KnowledgeErrorSpec("This workspace is not active."),
    "canceled": KnowledgeErrorSpec("Processing was canceled."),
    "unexpected_error": KnowledgeErrorSpec("Something went wrong while processing this document."),
}


def error_message(code: str) -> str:
    return ERRORS.get(code, ERRORS["unexpected_error"]).message


def is_transient(code: str | None) -> bool:
    return bool(code) and ERRORS.get(code, ERRORS["unexpected_error"]).transient


def is_retryable(code: str | None) -> bool:
    return not code or ERRORS.get(code, ERRORS["unexpected_error"]).retryable


class KnowledgeProcessingError(Exception):
    """A classified ingestion failure. ``str()`` is the safe message only."""

    def __init__(self, code: str, error_class: str | None = None):
        self.code = code if code in ERRORS else "unexpected_error"
        # Operator-only detail (e.g. ``rate_limited``), stored on the job; never shown to customers.
        self.error_class = error_class
        super().__init__(error_message(self.code))


class IngestionCanceled(Exception):
    """Raised inside a job when cancellation was requested."""


# ── Source types ─────────────────────────────────────────────────────────────
SOURCE_FILE_UPLOAD = "file_upload"
SOURCE_TYPES_ENABLED = (SOURCE_FILE_UPLOAD,)
SOURCE_TYPES_RESERVED = ("website", "api")      # no working ingestion yet
SOURCE_TYPES_ALL = SOURCE_TYPES_ENABLED + SOURCE_TYPES_RESERVED
SOURCE_TYPE_ALIASES = {"manual_upload": SOURCE_FILE_UPLOAD}   # pre-doc-13 default
SOURCE_ACTIVE = "active"
SOURCE_DELETED = "deleted"


def normalize_source_type(value: str | None) -> tuple[str | None, str | None]:
    """Return (source_type, error_code)."""
    raw = (value or SOURCE_FILE_UPLOAD).strip().lower()
    raw = SOURCE_TYPE_ALIASES.get(raw, raw)
    if raw in SOURCE_TYPES_ENABLED:
        return raw, None
    if raw in SOURCE_TYPES_RESERVED:
        return None, "source_type_not_available"
    return None, "invalid_source_type"


# ── Extraction ───────────────────────────────────────────────────────────────
MIN_MEANINGFUL_CHARS = 3     # letters/digits needed for a document or chunk to count

# ── Chunking (doc 21, D7) ────────────────────────────────────────────────────
CHUNK_SIZE_MIN = 100
CHUNK_SIZE_MAX = 4000
CHUNKING_STRATEGY = "recursive-character"
CHUNKING_STRATEGY_VERSION = "v2"
# Headings first (DOCX/Markdown ``#`` prefixes), then paragraphs, lines, sentences, words, characters.
CHUNK_SEPARATORS: tuple[str, ...] = ("\n# ", "\n## ", "\n### ", "\n\n", "\n", ". ", " ", "")
SEGMENT_JOINER = "\n\n"   # joins extracted segments (pages) into the canonical text


@dataclass(frozen=True)
class ChunkingConfig:
    """How a build's text was split. Frozen and self-validating; its ``signature`` is stored on
    each build so a configuration change can be detected and rebuilt (stage 8)."""

    size: int
    overlap: int
    strategy_version: str = CHUNKING_STRATEGY_VERSION
    separators: tuple[str, ...] = CHUNK_SEPARATORS

    def __post_init__(self):
        if not isinstance(self.size, int) or not CHUNK_SIZE_MIN <= self.size <= CHUNK_SIZE_MAX:
            raise ValueError(f"chunk size must be between {CHUNK_SIZE_MIN} and {CHUNK_SIZE_MAX}")
        if not isinstance(self.overlap, int) or self.overlap < 0 or self.overlap * 2 >= self.size:
            raise ValueError("chunk overlap must be >= 0 and less than half the chunk size")
        if not self.separators or not all(isinstance(x, str) for x in self.separators):
            raise ValueError("separators must be a non-empty tuple of strings")

    @property
    def separators_hash(self) -> str:
        return hashlib.sha256(json.dumps(list(self.separators)).encode()).hexdigest()[:8]

    @property
    def signature(self) -> str:
        """e.g. ``recursive-character-v2:800:120:1a2b3c4d``."""
        return f"{CHUNKING_STRATEGY}-{self.strategy_version}:{self.size}:{self.overlap}:{self.separators_hash}"

    def as_dict(self) -> dict:
        return {
            "strategy": CHUNKING_STRATEGY,
            "strategy_version": self.strategy_version,
            "size": self.size,
            "overlap": self.overlap,
            "separators": list(self.separators),
            "unit": "characters of normalized text",
        }


def current_chunking_config() -> ChunkingConfig:
    from app.core.config import settings

    return ChunkingConfig(size=int(settings.KNOWLEDGE_CHUNK_SIZE), overlap=int(settings.KNOWLEDGE_CHUNK_OVERLAP))


def token_estimate(text: str) -> int:
    """``ceil(len(text) / 4)`` (doc 21, D10). An approximation for sizing and display only: not
    the embedding model's tokenizer, never used for billing, quotas or provider limits."""
    return -(-len(text) // 4)

# ── Search limits ────────────────────────────────────────────────────────────
QUERY_MIN_CHARS = 1
QUERY_MAX_CHARS = 2000
TOP_K_DEFAULT = 5
TOP_K_MIN = 1
TOP_K_MAX = 20
RESULT_MAX_CHARS = 4000
SOURCE_FILTER_MAX_CHARS = 200

SearchQuery = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=QUERY_MIN_CHARS, max_length=QUERY_MAX_CHARS)
]
TopK = Annotated[int, Field(ge=TOP_K_MIN, le=TOP_K_MAX)]


class KnowledgeSearchParams(BaseModel):
    """Shared request body for portal and ``/v1`` search.

    Unknown fields (e.g. a client-supplied ``organization_id``) are ignored:
    the organization always comes from the authenticated principal.
    """

    model_config = ConfigDict(extra="ignore")

    query: SearchQuery
    top_k: TopK = TOP_K_DEFAULT
    source_id: Optional[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64,
                                                         pattern=r"^[A-Za-z0-9_-]+$")]] = None


def validate_query(query: str | None) -> str:
    q = (query or "").strip()
    if len(q) < QUERY_MIN_CHARS:
        raise ValueError("query must not be empty")
    if len(q) > QUERY_MAX_CHARS:
        raise ValueError(f"query must be at most {QUERY_MAX_CHARS} characters")
    return q


def validate_top_k(top_k) -> int:
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        try:
            if isinstance(top_k, bool):
                raise TypeError
            as_int = int(top_k)
            if str(as_int) != str(top_k).strip():
                raise ValueError
            top_k = as_int
        except (TypeError, ValueError):
            raise ValueError("top_k must be an integer") from None
    if not TOP_K_MIN <= top_k <= TOP_K_MAX:
        raise ValueError(f"top_k must be between {TOP_K_MIN} and {TOP_K_MAX}")
    return top_k


def truncate_result(text: str | None) -> str:
    text = text or ""
    return text if len(text) <= RESULT_MAX_CHARS else text[:RESULT_MAX_CHARS]
